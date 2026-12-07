"""Unified network policy (auto / proxy / direct) and protocol factories for all Friday outbound clients."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import imaplib
import ipaddress
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

from friday.config import (
    PROJECT_ROOT,
    get_net_mode,
    get_proxy_url,
    get_smart_dns,
    get_telegram_proxy,
    is_proxy_bypass_lan,
    normalize_proxy_url,
)
from friday.core.bg_pool import submit_bg
from friday.smart_dns import (
    configure_smart_dns,
    invalidate_smart_dns_cache,
    normalize_smart_dns,
    probe_smart_dns,
    smart_dns_override as smart_dns_override_ctx,
)

_NO_PROXY_DEFAULT = "localhost,127.0.0.1,::1,0.0.0.0,*.local"
_PROXY_ENV_VARS = (
    "ALL_PROXY",
    "all_proxy",
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
)
_LOCAL_SINGBOX_PORTS = (1081, 1082)
_PROXY_START_LOCK = threading.Lock()
_last_proxy_start_ts = 0.0
_WARMUP_LOCK = threading.Lock()
_WARMUP_STARTED = False

_SYS_PROXY_LOCK = threading.Lock()
_SYS_PROXY_CACHE: tuple[float, dict[str, Any]] | None = None
_SYS_PROXY_TTL_SEC = 5.0


def _capture_startup_env_proxy() -> str:
    for var in _PROXY_ENV_VARS:
        val = (os.environ.get(var) or "").strip()
        if val:
            norm = normalize_proxy_url(val)
            if norm:
                return norm
    return ""


_STARTUP_ENV_PROXY = _capture_startup_env_proxy()


def invalidate_network_cache() -> None:
    """Clear cached Windows system proxy and SmartDNS probe results."""
    global _SYS_PROXY_CACHE
    with _SYS_PROXY_LOCK:
        _SYS_PROXY_CACHE = None
    invalidate_smart_dns_cache()


def _is_port_open(host: str, port: int, timeout: float = 0.2) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _is_loopback_host(host: str) -> bool:
    h = (host or "").strip().lower().strip("[]")
    if h in {"127.0.0.1", "localhost", "::1", "0.0.0.0"}:
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def is_bypass_url(url: str) -> bool:
    """Return True if target URL is loopback/local/LAN and must bypass any remote proxy."""
    raw = (url or "").strip()
    if not raw:
        return False
    candidate = raw if "://" in raw else f"http://{raw}"
    try:
        host = (urlparse(candidate).hostname or "").strip().lower().rstrip(".")
    except Exception:
        return False
    if not host:
        return False
    if host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"} or host.endswith((".local", ".localhost")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
        return True
    if is_proxy_bypass_lan() and ip.is_private:
        return True
    return False


def _parse_windows_proxy_server(raw_server: str) -> tuple[str, str]:
    """Parse HKCU Internet Settings ProxyServer into (http_or_best_url, socks5_url)."""
    raw = (raw_server or "").strip()
    if not raw:
        return "", ""
    if "=" not in raw:
        url = raw if "://" in raw else f"http://{raw}"
        norm = normalize_proxy_url(url)
        return norm, (norm if norm.startswith("socks") else "")

    by_proto: dict[str, str] = {}
    for chunk in raw.split(";"):
        part = chunk.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        proto = k.strip().lower()
        val = v.strip()
        if not val:
            continue
        if "://" in val:
            by_proto[proto] = normalize_proxy_url(val)
        elif proto.startswith("socks"):
            # Windows Registry uses 'socks=host:port' for SOCKS5; stdlib urllib wrongly maps it to socks4://.
            by_proto[proto] = normalize_proxy_url(f"socks5://{val}")
        elif proto == "https":
            by_proto[proto] = normalize_proxy_url(f"http://{val}")
        else:
            by_proto[proto] = normalize_proxy_url(f"{proto}://{val}")

    socks_url = by_proto.get("socks") or by_proto.get("socks5") or ""
    http_url = by_proto.get("https") or by_proto.get("http") or socks_url
    return http_url, socks_url


def _read_windows_registry_proxy() -> dict[str, Any]:
    """Read raw Windows HKCU Internet Settings proxy entries (returns empty dict on non-Windows)."""
    if sys.platform != "win32":
        return {}
    try:
        import winreg

        key_path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            try:
                enabled_val, _ = winreg.QueryValueEx(key, "ProxyEnable")
            except OSError:
                enabled_val = 0
            try:
                server_val, _ = winreg.QueryValueEx(key, "ProxyServer")
            except OSError:
                server_val = ""
            try:
                override_val, _ = winreg.QueryValueEx(key, "ProxyOverride")
            except OSError:
                override_val = ""
        return {
            "enable": int(enabled_val or 0),
            "server": str(server_val or ""),
            "override": str(override_val or ""),
        }
    except Exception:
        return {}


def detect_windows_system_proxy(*, use_cache: bool = True) -> dict[str, Any]:
    """Detect Windows system proxy cleanly, fixing socks= -> socks5:// and probing dead local ports."""
    global _SYS_PROXY_CACHE
    now = time.monotonic()
    if use_cache:
        with _SYS_PROXY_LOCK:
            if _SYS_PROXY_CACHE is not None and (now - _SYS_PROXY_CACHE[0]) < _SYS_PROXY_TTL_SEC:
                return dict(_SYS_PROXY_CACHE[1])

    reg = _read_windows_registry_proxy()
    enabled = bool(reg.get("enable")) and bool((reg.get("server") or "").strip())
    if not enabled:
        info = {
            "enabled": False,
            "raw": "",
            "url": "",
            "socks_url": "",
            "override": str(reg.get("override") or ""),
            "reachable": False,
            "source": "none",
        }
        with _SYS_PROXY_LOCK:
            _SYS_PROXY_CACHE = (now, info)
        return dict(info)

    raw_srv = str(reg.get("server") or "")
    url, socks_url = _parse_windows_proxy_server(raw_srv)
    primary = url or socks_url
    reachable = False
    if primary:
        parsed = urlparse(primary)
        host = parsed.hostname or ""
        port = parsed.port or (1080 if primary.startswith("socks") else 8080)
        if _is_loopback_host(host):
            reachable = _is_port_open(host, port, timeout=0.15)
        else:
            reachable = True

    info = {
        "enabled": True,
        "raw": raw_srv,
        "url": url,
        "socks_url": socks_url,
        "override": str(reg.get("override") or ""),
        "reachable": reachable,
        "source": "windows_registry",
    }
    with _SYS_PROXY_LOCK:
        _SYS_PROXY_CACHE = (now, info)
    return dict(info)


def ensure_local_proxy_running(proxy_url: str, *, wait_ready: bool = True) -> bool:
    """Auto-start local data/proxy/sing-box.exe when targeting ports 1081/1082 and closed."""
    global _last_proxy_start_ts
    raw = (proxy_url or "").strip()
    if not raw:
        return False
    try:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").strip().lower()
        port = parsed.port
    except Exception:
        return False

    if host not in ("127.0.0.1", "localhost") or port not in _LOCAL_SINGBOX_PORTS:
        return False
    if _is_port_open(host, port):
        return True

    with _PROXY_START_LOCK:
        if _is_port_open(host, port):
            return True
        now = time.monotonic()
        if (now - _last_proxy_start_ts) < 5.0:
            return False

        exe = PROJECT_ROOT / "data" / "proxy" / "sing-box.exe"
        cfg = PROJECT_ROOT / "data" / "proxy" / "config.json"
        if not exe.is_file() or not cfg.is_file():
            return False

        _last_proxy_start_ts = now
        kwargs: dict[str, Any] = {
            "cwd": str(exe.parent),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            kwargs["creationflags"] = (
                subprocess.CREATE_NO_WINDOW
                | subprocess.DETACHED_PROCESS
                | subprocess.CREATE_NEW_PROCESS_GROUP
            )
        try:
            subprocess.Popen([str(exe), "run", "-c", str(cfg)], **kwargs)
        except Exception:
            return False

    if not wait_ready:
        return False

    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        if _is_port_open(host, port, timeout=0.15):
            return True
        time.sleep(0.1)
    return False


def resolve_effective_proxy(
    target_url: str = "",
    *,
    protocol: str = "http",
    wait_ready: bool = True,
    net_mode_override: str | None = None,
    proxy_override: str | None = None,
) -> str:
    """Resolve the active proxy URL for target_url under NetworkPolicy (auto | proxy | direct)."""
    if target_url and is_bypass_url(target_url):
        return ""

    mode = (net_mode_override or get_net_mode() or "auto").strip().lower()
    if mode in {"direct", "smartdns"}:
        return ""

    if mode == "proxy":
        px = normalize_proxy_url(proxy_override) if proxy_override is not None else get_proxy_url()
        if px:
            ensure_local_proxy_running(px, wait_ready=wait_ready)
        return px

    # mode == "auto": Windows system proxy (if reachable) -> pre-existing shell env proxy -> direct/TUN VPN
    sys_info = detect_windows_system_proxy()
    if sys_info.get("enabled") and sys_info.get("reachable"):
        if protocol in {"socks", "telethon", "imap"} and sys_info.get("socks_url"):
            return str(sys_info["socks_url"])
        return str(sys_info.get("url") or sys_info.get("socks_url") or "")

    if _STARTUP_ENV_PROXY:
        parsed = urlparse(_STARTUP_ENV_PROXY)
        host = parsed.hostname or ""
        port = parsed.port or (1080 if _STARTUP_ENV_PROXY.startswith("socks") else 8080)
        if not _is_loopback_host(host) or _is_port_open(host, port, timeout=0.15):
            return _STARTUP_ENV_PROXY

    return ""


def get_network_status_snapshot() -> dict[str, Any]:
    """Return non-blocking diagnostic snapshot of current NetworkPolicy state for UI & health."""
    mode = get_net_mode()
    cfg_proxy = get_proxy_url()
    cfg_smart_dns = get_smart_dns()
    sys_info = detect_windows_system_proxy()
    eff = resolve_effective_proxy(wait_ready=False)

    if mode == "direct":
        source = "direct"
        summary = "Напрямую (системный прокси игнорируется)"
    elif mode == "smartdns":
        if cfg_smart_dns == "auto":
            source = "smartdns"
            summary = "SmartDNS (Авто-подбор для ИИ и голоса)"
        elif cfg_smart_dns:
            source = "smartdns"
            summary = f"SmartDNS (только ИИ): {cfg_smart_dns}"
        else:
            source = "direct"
            summary = "SmartDNS (адрес не задан → напрямую)"
    elif mode == "proxy":
        if eff:
            source = "explicit"
            summary = f"Свой прокси: {eff}"
        else:
            source = "direct"
            summary = "Режим прокси (адрес не задан → напрямую)"
    else:
        if sys_info.get("enabled") and sys_info.get("reachable") and eff:
            source = "windows_system"
            summary = f"Авто · системный прокси Windows ({eff})"
        elif sys_info.get("enabled") and not sys_info.get("reachable"):
            source = "windows_unreachable_fallback"
            summary = f"Авто · системный прокси ({sys_info.get('raw')}) не отвечает → напрямую / VPN"
        elif eff and _STARTUP_ENV_PROXY:
            source = "env"
            summary = f"Авто · прокси из среды ({eff})"
        else:
            source = "direct"
            summary = "Авто · напрямую / VPN (TUN)"

    return {
        "net_mode": mode,
        "configured_proxy": cfg_proxy,
        "configured_smart_dns": cfg_smart_dns,
        "bypass_lan": is_proxy_bypass_lan(),
        "effective_proxy": eff,
        "source": source,
        "system_proxy": sys_info,
        "summary": summary,
    }


def apply_global_proxy(*, wait_ready: bool = True) -> str:
    """Sync process proxy & SmartDNS policy with resolved NetworkPolicy."""
    mode = get_net_mode()
    configure_smart_dns(get_smart_dns() if mode == "smartdns" else "")
    proxy_url = resolve_effective_proxy(wait_ready=wait_ready)
    os.environ["NO_PROXY"] = _NO_PROXY_DEFAULT
    os.environ["no_proxy"] = _NO_PROXY_DEFAULT
    if proxy_url:
        for var in _PROXY_ENV_VARS:
            os.environ[var] = proxy_url
    else:
        for var in _PROXY_ENV_VARS:
            os.environ.pop(var, None)
    return proxy_url


def build_clean_subprocess_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return subprocess env stripped of Friday proxy variables so local GUI/MCP/Electron apps never choke."""
    env = os.environ.copy()
    for var in _PROXY_ENV_VARS:
        env.pop(var, None)
    env["NO_PROXY"] = _NO_PROXY_DEFAULT
    env["no_proxy"] = _NO_PROXY_DEFAULT
    if extra:
        for k, v in extra.items():
            if v is not None:
                env[str(k)] = str(v)
    return env


def build_genai_http_options(*, wait_proxy: bool = True) -> Any:
    """Build google-genai HttpOptions with trust_env=False and resolved proxy."""
    from google.genai import types

    proxy_url = apply_global_proxy(wait_ready=wait_proxy)
    retry_opts = types.HttpRetryOptions(attempts=1)
    client_args: dict[str, Any] = {"trust_env": False}
    async_client_args: dict[str, Any] = {"trust_env": False}
    if proxy_url:
        client_args["proxy"] = proxy_url
        async_client_args["proxy"] = proxy_url
    return types.HttpOptions(
        timeout=12000,
        client_args=client_args,
        async_client_args=async_client_args,
        retry_options=retry_opts,
    )


def get_httpx_client_kwargs(
    target_url: str = "",
    *,
    proxy_override: str | None = None,
) -> dict[str, Any]:
    """Return safe httpx2 client kwargs (always trust_env=False, bypassing localhost/LAN)."""
    if target_url and is_bypass_url(target_url):
        return {"trust_env": False}
    if proxy_override is not None:
        px = normalize_proxy_url(proxy_override)
    else:
        px = resolve_effective_proxy(target_url)
    if not px:
        return {"trust_env": False}
    return {"trust_env": False, "proxy": px}


def _to_socks5h(proxy_url: str) -> str:
    if proxy_url.lower().startswith("socks5://"):
        return "socks5h://" + proxy_url[len("socks5://") :]
    return proxy_url


def get_requests_proxies(target_url: str = "") -> dict[str, str]:
    """Return proxy mapping for requests clients with remote DNS (socks5h)."""
    proxy_url = resolve_effective_proxy(target_url)
    if not proxy_url:
        return {}
    req_url = _to_socks5h(proxy_url)
    return {"http": req_url, "https": req_url}


def build_requests_session(target_url: str = "") -> Any:
    """Create a requests.Session with trust_env=False and resolved remote-DNS proxy."""
    import requests

    sess = requests.Session()
    sess.trust_env = False
    proxies = get_requests_proxies(target_url)
    if proxies:
        sess.proxies.update(proxies)
    return sess


def build_aiohttp_kwargs(
    target_url: str = "",
    *,
    proxy_override: str | None = None,
) -> dict[str, Any]:
    """Build aiohttp.ClientSession / edge_tts kwargs with rdns=True for SOCKS5 and trust_env=False."""
    if target_url and is_bypass_url(target_url):
        return {"trust_env": False}
    if proxy_override is not None:
        px = normalize_proxy_url(proxy_override)
    else:
        px = resolve_effective_proxy(target_url, protocol="socks")
    if not px:
        return {"trust_env": False}
    low = px.lower()
    if low.startswith("socks"):
        from aiohttp_socks import ProxyConnector

        clean_url = "socks5://" + px[len("socks5h://") :] if low.startswith("socks5h://") else px
        return {
            "trust_env": False,
            "connector": ProxyConnector.from_url(clean_url, rdns=True, family=socket.AF_INET),
        }
    return {"trust_env": False, "proxy": px}


def build_ws_connect_kwargs(target_url: str = "") -> dict[str, Any]:
    """Return proxy kwargs for websockets.sync.client.connect (explicit None disables env proxy)."""
    px = resolve_effective_proxy(target_url)
    return {"proxy": px or None}


def _parse_proxy_parts(proxy_url: str) -> dict[str, Any] | None:
    if not proxy_url:
        return None
    parsed = urlparse(proxy_url)
    if not parsed.hostname or not parsed.port:
        return None
    scheme = (parsed.scheme or "socks5").lower()
    return {
        "scheme": scheme,
        "host": parsed.hostname,
        "port": int(parsed.port),
        "username": unquote(parsed.username) if parsed.username else None,
        "password": unquote(parsed.password) if parsed.password else None,
    }


def parse_telegram_proxy(raw_proxy: str) -> dict[str, Any] | None:
    """Parse dedicated Telegram proxy (tg://proxy?..., t.me/proxy?..., tg://socks?..., host:port:secret, socks5://...)."""
    raw = (raw_proxy or "").strip()
    if not raw:
        return None

    low = raw.lower()
    if (
        low.startswith(("tg://proxy", "tg:proxy", "https://t.me/proxy", "http://t.me/proxy"))
        or (low.startswith(("t.me/proxy", "telegram.me/proxy")))
    ):
        norm_uri = raw if "://" in raw else f"https://{raw}"
        parsed = urlparse(norm_uri)
        qs = parse_qs(parsed.query, keep_blank_values=False)
        host = (qs.get("server") or [""])[0].strip()
        port_raw = (qs.get("port") or [""])[0].strip()
        secret = (qs.get("secret") or [""])[0].strip()
        if not host or not port_raw.isdigit() or not secret:
            return None
        port = int(port_raw)
        if not (1 <= port <= 65535):
            return None
        return {"kind": "mtproto", "host": host, "port": port, "secret": secret}

    if low.startswith("mtproto://"):
        parsed = urlparse(raw)
        host = (parsed.hostname or "").strip()
        port = parsed.port
        secret = unquote(parsed.username or "").strip()
        if not host or not port or not secret:
            return None
        return {"kind": "mtproto", "host": host, "port": int(port), "secret": secret}

    if "://" not in raw:
        parts3 = raw.split(":")
        if len(parts3) == 3 and parts3[0].strip() and parts3[1].strip().isdigit() and parts3[2].strip():
            port = int(parts3[1].strip())
            if 1 <= port <= 65535:
                return {
                    "kind": "mtproto",
                    "host": parts3[0].strip(),
                    "port": port,
                    "secret": parts3[2].strip(),
                }

    if (
        low.startswith(("tg://socks", "tg:socks", "https://t.me/socks", "http://t.me/socks"))
        or low.startswith(("t.me/socks", "telegram.me/socks"))
    ):
        norm_uri = raw if "://" in raw else f"https://{raw}"
        parsed = urlparse(norm_uri)
        qs = parse_qs(parsed.query, keep_blank_values=False)
        host = (qs.get("server") or [""])[0].strip()
        port_raw = (qs.get("port") or [""])[0].strip()
        if not host or not port_raw.isdigit():
            return None
        port = int(port_raw)
        if not (1 <= port <= 65535):
            return None
        user = (qs.get("user") or [""])[0].strip() or None
        pwd = (qs.get("pass") or [""])[0].strip() or None
        auth = ""
        if user:
            auth = quote(user, safe="")
            if pwd is not None:
                auth += f":{quote(pwd, safe='')}"
            auth += "@"
        return {
            "kind": "socks5",
            "host": host,
            "port": port,
            "username": user,
            "password": pwd,
            "url": f"socks5://{auth}{host}:{port}",
        }

    norm = normalize_proxy_url(raw)
    parts = _parse_proxy_parts(norm)
    if not parts:
        return None
    return {
        "kind": parts["scheme"],
        "host": parts["host"],
        "port": parts["port"],
        "username": parts["username"],
        "password": parts["password"],
        "url": norm,
    }


def _pysocks_dict_from_parts(parts: dict[str, Any]) -> dict[str, Any]:
    import socks

    scheme = str(parts.get("kind") or parts.get("scheme") or "socks5").lower()
    if scheme.startswith("socks5"):
        ptype = socks.SOCKS5
    elif scheme.startswith("socks4"):
        ptype = socks.SOCKS4
    else:
        ptype = socks.HTTP
    out: dict[str, Any] = {
        "proxy_type": ptype,
        "addr": parts["host"],
        "port": int(parts["port"]),
        "rdns": True,
    }
    if parts.get("username"):
        out["username"] = parts["username"]
    if parts.get("password"):
        out["password"] = parts["password"]
    return out


def build_telethon_proxy() -> dict[str, Any] | None:
    """Build PySocks dict for Telethon MTProto clients with rdns=True and auth support."""
    px = resolve_effective_proxy(protocol="telethon")
    parts = _parse_proxy_parts(px)
    if not parts:
        return None
    return _pysocks_dict_from_parts(parts)


def build_telethon_client_proxy_kwargs(telegram_proxy_override: str | None = None) -> dict[str, Any]:
    """Return TelegramClient proxy/connection kwargs, preferring TELEGRAM_PROXY (MTProto or SOCKS5/HTTP)."""
    raw = telegram_proxy_override if telegram_proxy_override is not None else get_telegram_proxy()
    parsed = parse_telegram_proxy(raw) if raw else None
    if parsed:
        if parsed["kind"] == "mtproto":
            from telethon.network.connection import ConnectionTcpMTProxyRandomizedIntermediate

            return {
                "connection": ConnectionTcpMTProxyRandomizedIntermediate,
                "proxy": (parsed["host"], int(parsed["port"]), parsed["secret"]),
            }
        return {"proxy": _pysocks_dict_from_parts(parsed)}
    px = build_telethon_proxy()
    return {"proxy": px} if px else {}


def get_telegram_http_proxy(telegram_proxy_override: str | None = None) -> str:
    """Return SOCKS5/HTTP URL from TELEGRAM_PROXY for Bot API httpx2 clients (empty for MTProto)."""
    raw = telegram_proxy_override if telegram_proxy_override is not None else get_telegram_proxy()
    parsed = parse_telegram_proxy(raw) if raw else None
    if not parsed or parsed["kind"] == "mtproto":
        return ""
    return str(parsed.get("url") or "")


def build_httplib2_http(timeout: int = 15) -> Any:
    """Create proxy-aware httplib2.Http preserving username/password and rdns=True."""
    import httplib2
    import socks

    px = resolve_effective_proxy()
    parts = _parse_proxy_parts(px)
    if not parts:
        return httplib2.Http(timeout=timeout)
    ptype = socks.PROXY_TYPE_HTTP if parts["scheme"].startswith("http") else socks.PROXY_TYPE_SOCKS5
    proxy_info = httplib2.ProxyInfo(
        ptype,
        parts["host"],
        parts["port"],
        proxy_rdns=True,
        proxy_user=parts["username"],
        proxy_pass=parts["password"],
    )
    return httplib2.Http(proxy_info=proxy_info, timeout=timeout)


def open_imap_ssl(host: str, port: int = 993, timeout: float = 12.0) -> imaplib.IMAP4_SSL:
    """Open IMAP4_SSL connection, tunneling via PySocks with rdns=True when a proxy is active."""
    px = resolve_effective_proxy(host, protocol="imap")
    parts = _parse_proxy_parts(px)
    if not parts:
        return imaplib.IMAP4_SSL(host, port, timeout=timeout)

    import socks

    ptype = socks.HTTP if parts["scheme"].startswith("http") else socks.SOCKS5

    class _ProxiedIMAP4SSL(imaplib.IMAP4_SSL):
        def _create_socket(self, sock_timeout: Any) -> socket.socket:
            sock = socks.socksocket()
            sock.set_proxy(
                ptype,
                parts["host"],
                parts["port"],
                rdns=True,
                username=parts["username"],
                password=parts["password"],
            )
            if sock_timeout is not None:
                sock.settimeout(sock_timeout)
            sock.connect((self.host, self.port))
            return self.ssl_context.wrap_socket(sock, server_hostname=self.host)

    return _ProxiedIMAP4SSL(host, port, timeout=timeout)


def check_proxy_connection(test_google: bool = True) -> dict[str, Any]:
    """Check whether resolved NetworkPolicy reaches external services (CLI & diagnostics)."""
    snap = get_network_status_snapshot()
    proxy_url = snap["effective_proxy"]
    if not proxy_url:
        return {
            "enabled": False,
            "proxy_url": "",
            "net_mode": snap["net_mode"],
            "source": snap["source"],
            "status": "direct",
            "message": snap["summary"],
        }

    parsed = urlparse(proxy_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 1080

    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=1.5):
            pass
    except OSError as exc:
        return {
            "enabled": True,
            "proxy_url": proxy_url,
            "net_mode": snap["net_mode"],
            "source": snap["source"],
            "host": host,
            "port": port,
            "port_open": False,
            "status": "proxy_unreachable",
            "error": f"Порт прокси {host}:{port} не отвечает ({exc}). Запусти свой прокси-клиент.",
        }

    tcp_ms = round((time.perf_counter() - t0) * 1000, 1)
    result: dict[str, Any] = {
        "enabled": True,
        "proxy_url": proxy_url,
        "net_mode": snap["net_mode"],
        "source": snap["source"],
        "host": host,
        "port": port,
        "port_open": True,
        "tcp_ms": tcp_ms,
        "status": "port_open",
    }

    if not test_google:
        return result

    t_api = time.perf_counter()
    try:
        import httpx2

        kw = get_httpx_client_kwargs("https://generativelanguage.googleapis.com/", proxy_override=proxy_url)
        with httpx2.Client(**kw, timeout=4.0) as client:
            resp = client.get("https://generativelanguage.googleapis.com/")
        api_ms = round((time.perf_counter() - t_api) * 1000, 1)
        result["google_reachable"] = True
        result["http_status"] = resp.status_code
        result["google_ms"] = api_ms
        result["status"] = "ok"
    except Exception as exc:
        api_ms = round((time.perf_counter() - t_api) * 1000, 1)
        result["google_reachable"] = False
        result["google_ms"] = api_ms
        result["status"] = "tunnel_error"
        result["error"] = str(exc)

    return result


def run_network_diagnostics(
    *,
    net_mode_override: str | None = None,
    proxy_override: str | None = None,
    smart_dns_override: str | None = None,
) -> dict[str, Any]:
    """Run parallel connectivity probes for active LLM, Edge-TTS, and Telegram API."""
    import httpx2
    from friday.config import get_llm_provider, get_openai_compat_base_url

    invalidate_network_cache()
    mode = (net_mode_override or get_net_mode() or "auto").strip().lower()
    if mode not in {"auto", "proxy", "smartdns", "direct"}:
        mode = "auto"

    sdns = (
        normalize_smart_dns(smart_dns_override)
        if smart_dns_override is not None
        else get_smart_dns()
    )

    eff_ext = resolve_effective_proxy(
        "https://api.telegram.org/",
        wait_ready=True,
        net_mode_override=mode,
        proxy_override=proxy_override,
    )

    provider = (get_llm_provider() or "gemini").strip().lower()
    if provider == "groq":
        llm_label = "LLM (Groq)"
        llm_url = "https://api.groq.com/openai/v1/models"
    elif provider == "openai_compat":
        base = (get_openai_compat_base_url() or "https://openrouter.ai/api/v1").strip().rstrip("/")
        llm_label = "LLM (Compat/Ollama)"
        llm_url = base if base.endswith("/models") else f"{base}/models"
    else:
        llm_label = "LLM (Gemini)"
        llm_url = "https://generativelanguage.googleapis.com/generate_204"

    targets = [
        ("llm", llm_label, llm_url),
        ("edge_tts", "Голос (Edge-TTS)", "https://speech.platform.bing.com/"),
        ("telegram", "Telegram API", "https://api.telegram.org/"),
    ]

    def _probe(item: tuple[str, str, str]) -> dict[str, Any]:
        cid, name, url = item
        px_for_target = "" if is_bypass_url(url) else eff_ext
        kw: dict[str, Any] = {"trust_env": False, "timeout": 4.5, "follow_redirects": False}
        if px_for_target:
            kw["proxy"] = px_for_target
        t0 = time.perf_counter()
        try:
            with smart_dns_override_ctx(sdns if mode == "smartdns" else ""):
                with httpx2.Client(**kw) as client:
                    resp = client.get(url)
            ms = int(round((time.perf_counter() - t0) * 1000))
            body_low = (resp.text or "")[:300].lower() if resp.status_code >= 400 else ""
            if cid == "llm" and ("location" in body_low or "region" in body_low or "not supported" in body_low):
                return {
                    "id": cid,
                    "name": name,
                    "ok": False,
                    "status_code": resp.status_code,
                    "latency_ms": ms,
                    "region_blocked": True,
                    "detail": "Регион заблокирован (HTTP 400/403)",
                }
            # Any HTTP response (<500) proves TCP + TLS + proxy tunnel work end-to-end
            ok = resp.status_code < 500
            return {
                "id": cid,
                "name": name,
                "ok": ok,
                "status_code": resp.status_code,
                "latency_ms": ms,
                "region_blocked": False,
                "detail": f"HTTP {resp.status_code} · {ms} мс",
            }
        except Exception as exc:
            ms = int(round((time.perf_counter() - t0) * 1000))
            return {
                "id": cid,
                "name": name,
                "ok": False,
                "status_code": 0,
                "latency_ms": ms,
                "region_blocked": False,
                "detail": f"{type(exc).__name__}: {str(exc)[:110]}",
            }

    with ThreadPoolExecutor(max_workers=3) as pool:
        checks = list(pool.map(_probe, targets))

    if mode == "smartdns":
        sdns_res = probe_smart_dns(sdns)
        checks.insert(
            0,
            {
                "id": "smartdns",
                "name": "SmartDNS (ИИ)",
                "ok": bool(sdns_res.get("ok")),
                "status_code": 200 if sdns_res.get("ok") else 0,
                "latency_ms": int(sdns_res.get("latency_ms") or 0),
                "region_blocked": False,
                "detail": (
                    f"{sdns_res['ips'][0]} · {sdns_res['latency_ms']} мс"
                    if sdns_res.get("ok") and sdns_res.get("ips")
                    else str(sdns_res.get("error") or "Не отвечает")
                ),
            },
        )

    all_ok = all(c["ok"] for c in checks)
    hint = ""
    if mode == "smartdns" and not sdns:
        hint = "Выбран режим SmartDNS, но адрес не задан (укажи DoH URL или IP)."
    elif mode == "smartdns" and not checks[0]["ok"]:
        hint = "SmartDNS не смог разрешить домен ИИ — проверь адрес или выбери Прокси/VPN."
    elif any(c.get("region_blocked") for c in checks):
        hint = "Google заблокировал регион — включи VPN, SmartDNS (только для ИИ) или «Свой прокси»."
    elif mode == "proxy" and not eff_ext:
        hint = "Выбран режим «Свой прокси», но адрес прокси не задан."
    elif eff_ext and not all_ok:
        parsed = urlparse(eff_ext)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 1080
        if _is_loopback_host(host) and not _is_port_open(host, port, timeout=0.2):
            hint = f"Локальный прокси {host}:{port} не отвечает — проверь, запущен ли v2rayN / Clash / Hiddify."
        else:
            hint = "Часть сервисов недоступна через текущий канал — проверь работу VPN/прокси."
    elif not all_ok:
        hint = "Нет доступа к части облачных сервисов — в РФ обычно нужен VPN, SmartDNS или прокси."

    return {
        "ok": all_ok,
        "net_mode": mode,
        "effective_proxy": eff_ext,
        "smart_dns": sdns if mode == "smartdns" else "",
        "checks": checks,
        "hint": hint,
    }


def reload_all_network_clients(panel: Any = None) -> list[str]:
    """Invalidate proxy cache, re-apply global policy, and reload every active network client."""
    invalidate_network_cache()
    apply_global_proxy(wait_ready=False)
    reloaded: list[str] = []

    if panel is not None and getattr(panel, "agent", None) is not None:
        try:
            panel.agent.reload_network()
            reloaded.append("agent")
        except Exception:
            pass
    else:
        for mod_path, fn_name in (
            ("friday.core.groq_client", "reset_groq_http_client"),
            ("friday.core.openai_compat", "reset_openai_compat_http_client"),
        ):
            try:
                mod = __import__(mod_path, fromlist=[fn_name])
                getattr(mod, fn_name)()
                reloaded.append(fn_name)
            except Exception:
                pass

    if panel is not None and getattr(panel, "speaker", None) is not None:
        try:
            panel.speaker.reload_client()
            reloaded.append("speaker")
        except Exception:
            pass

    for mod_path, fn_name, label in (
        ("friday.tools.telegram_bot", "reload_telegram_bot", "telegram_bot"),
        ("friday.tools.ayugram_bridge", "ayugram_reload", "ayugram"),
        ("friday.tools.tg_call", "tg_call_reload", "tg_call"),
    ):
        try:
            mod = __import__(mod_path, fromlist=[fn_name])
            getattr(mod, fn_name)()
            reloaded.append(label)
        except Exception:
            pass

    if panel is not None and getattr(panel, "voice", None) is not None:
        try:
            panel.voice.reload_wake_engine()
            reloaded.append("voice_stt")
        except Exception:
            pass

    return reloaded


def warm_api_connections_async() -> None:
    """Warm local proxy tunnel, DNS resolution, and TLS handshake in a single background thread."""
    global _WARMUP_STARTED
    with _WARMUP_LOCK:
        if _WARMUP_STARTED:
            return
        _WARMUP_STARTED = True

    def _worker() -> None:
        try:
            proxy_url = apply_global_proxy()
            import httpx2
            from friday.config import get_llm_provider, get_openai_compat_base_url

            provider = (get_llm_provider() or "gemini").strip().lower()
            probe_url = "https://generativelanguage.googleapis.com/generate_204"
            if provider == "groq":
                probe_url = "https://api.groq.com/openai/v1/models"
            elif provider == "openai_compat":
                base = (get_openai_compat_base_url() or "").strip()
                if base.startswith(("http://", "https://")):
                    parsed = urlparse(base)
                    if parsed.scheme and parsed.netloc:
                        probe_url = f"{parsed.scheme}://{parsed.netloc}/"

            kwargs = get_httpx_client_kwargs(
                probe_url,
                proxy_override=(proxy_url if proxy_url else ""),
            )
            with httpx2.Client(**kwargs, timeout=3.0, follow_redirects=False) as client:
                client.head(probe_url)
        except Exception:
            pass

    submit_bg("net-warmup", _worker)


def __getattr__(name: str) -> Any:
    if name == "httpx2":
        import httpx2 as _httpx2

        globals()["httpx2"] = _httpx2
        return _httpx2
    if name == "types":
        from google.genai import types as _types

        globals()["types"] = _types
        return _types
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")
