"""Scoped AI-only SmartDNS resolver (DoH + DoT-853 + UDP-53) and selective socket.getaddrinfo hook."""

from __future__ import annotations

import base64
from contextlib import contextmanager
import ipaddress
import random
import socket
import ssl
import struct
import threading
import time
from typing import Any
from urllib.parse import urlparse

import httpx2

SMART_DNS_AI_DOMAINS: frozenset[str] = frozenset(
    {
        "generativelanguage.googleapis.com",
        "aiplatform.googleapis.com",
        "api.groq.com",
        "api.openai.com",
        "openrouter.ai",
        "api.anthropic.com",
        "api.deepgram.com",
        "speech.platform.bing.com",
        "api.fish.audio",
    }
)

SMART_DNS_AUTO_AI_POOL: tuple[str, ...] = (
    "https://cf.dns-ai.ru/dns-query",
    "https://dns.dns-ai.ru/dns-query",
    "tls://dns.malw.link",
    "https://dns.comss.one/dns-query",
)
SMART_DNS_AUTO_VOICE_POOL: tuple[str, ...] = (
    "https://dns.comss.one/dns-query",
    "https://cf.dns-ai.ru/dns-query",
    "tls://dns.malw.link",
)

_ORIG_GETADDRINFO = socket.getaddrinfo
_HOOK_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()
_DNS_CACHE: dict[tuple[str, str], tuple[float, list[str]]] = {}
_TLS_OK_CACHE: dict[tuple[str, str], tuple[float, bool]] = {}
_AUTO_VIA_CACHE: dict[str, tuple[float, str]] = {}
_CACHE_TTL_SEC = 300.0
_ACTIVE_SERVER = ""
_UNSET = object()
_THREAD_STATE = threading.local()


def _in_resolver() -> bool:
    return bool(getattr(_THREAD_STATE, "resolving", False))


def is_smart_dns_target_host(host: str) -> bool:
    """Return True strictly for allowlisted cloud AI API hostnames (never localhost/LAN/browsers)."""
    clean = (host or "").strip().lower().rstrip(".")
    return bool(clean and clean in SMART_DNS_AI_DOMAINS)


def normalize_smart_dns(raw: str) -> str:
    """Normalize SmartDNS endpoint ('auto', DoH https://..., DoT tls://..., bare hostname, or IPv4[:port])."""
    clean = (raw or "").strip()
    if not clean or clean.lower() in {"off", "none", "false", "direct", "0"}:
        return ""

    low = clean.lower()
    if low == "auto":
        return "auto"
    if low.startswith(("https://", "http://")):
        return clean
    if low.startswith("tls://"):
        body = clean[6:].split("/", 1)[0].strip()
        if not body:
            return ""
        return f"tls://{body}"

    host_part = clean
    port_part: int | None = None
    if ":" in clean and clean.count(":") == 1:
        h_cand, p_cand = clean.split(":", 1)
        if p_cand.isdigit() and 1 <= int(p_cand) <= 65535:
            host_part = h_cand.strip()
            port_part = int(p_cand)

    try:
        ip = ipaddress.IPv4Address(host_part)
        return f"{ip}:{port_part}" if port_part else str(ip)
    except ValueError:
        pass

    bare = clean.rstrip("/")
    return f"https://{bare}/dns-query" if "/" not in bare else f"https://{bare}"


def invalidate_smart_dns_cache() -> None:
    """Clear cached SmartDNS A-record resolutions and TLS probe results."""
    with _CACHE_LOCK:
        _DNS_CACHE.clear()
        _TLS_OK_CACHE.clear()
        _AUTO_VIA_CACHE.clear()


def _build_dns_query_a(domain: str, tx_id: int = 0) -> bytes:
    """Build a minimal RFC 1035 DNS A-record query packet."""
    qid = (tx_id or random.randint(1, 65534)) & 0xFFFF
    header = struct.pack("!HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    labels: list[bytes] = []
    for part in (domain or "").strip(".").split("."):
        b = part.encode("idna")[:63]
        if b:
            labels.append(bytes([len(b)]) + b)
    qname = b"".join(labels) + b"\x00"
    question = struct.pack("!HH", 1, 1)  # TYPE=A, CLASS=IN
    return header + qname + question


def _skip_dns_name(packet: bytes, offset: int) -> int:
    """Advance offset past a DNS domain name (supporting RFC 1035 0xC0 compression pointers)."""
    n = len(packet)
    seen = 0
    pos = offset
    while pos < n and seen < 128:
        length = packet[pos]
        if length == 0:
            return pos + 1
        if (length & 0xC0) == 0xC0:
            return min(n, pos + 2)
        pos += 1 + length
        seen += 1
    return n


def _parse_dns_response_a(packet: bytes) -> list[str]:
    """Extract deduplicated IPv4 A records from an RFC 1035 DNS response packet."""
    if not packet or len(packet) < 12:
        return []
    _qid, _flags, qdcount, ancount, _nscount, _arcount = struct.unpack("!HHHHHH", packet[:12])
    pos = 12
    for _ in range(qdcount):
        pos = _skip_dns_name(packet, pos)
        pos += 4
        if pos > len(packet):
            return []

    ips: list[str] = []
    for _ in range(ancount):
        if pos >= len(packet):
            break
        pos = _skip_dns_name(packet, pos)
        if pos + 10 > len(packet):
            break
        rtype, rclass, _ttl, rdlen = struct.unpack("!HHIH", packet[pos : pos + 10])
        pos += 10
        if pos + rdlen > len(packet):
            break
        rdata = packet[pos : pos + rdlen]
        pos += rdlen
        if rtype == 1 and rclass == 1 and rdlen == 4:
            ip_str = socket.inet_ntoa(rdata)
            if ip_str not in {"0.0.0.0", "127.0.0.1", "255.255.255.255"} and ip_str not in ips:
                ips.append(ip_str)
    return ips


def _query_dot_ips(domain: str, server_or_host: str, timeout: float) -> list[str]:
    """Resolve A records over DNS-over-TLS (RFC 7858, port 853) using stdlib ssl."""
    raw = (server_or_host or "").strip()
    if raw.lower().startswith("tls://"):
        raw = raw[6:]
    host_part = raw.split("/", 1)[0].strip()
    if ":" in host_part and host_part.count(":") == 1:
        host, port_s = host_part.split(":", 1)
        port = int(port_s) if port_s.isdigit() else 853
    else:
        host, port = host_part, 853
    if not host:
        return []

    pkt = _build_dns_query_a(domain)
    framed = struct.pack("!H", len(pkt)) + pkt
    ctx = ssl.create_default_context()
    with socket.create_connection((host, port), timeout=timeout) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as tls_sock:
            tls_sock.settimeout(timeout)
            tls_sock.sendall(framed)
            hdr = b""
            while len(hdr) < 2:
                chunk = tls_sock.recv(2 - len(hdr))
                if not chunk:
                    return []
                hdr += chunk
            resp_len = struct.unpack("!H", hdr)[0]
            if resp_len < 12 or resp_len > 8192:
                return []
            buf = b""
            while len(buf) < resp_len:
                chunk = tls_sock.recv(resp_len - len(buf))
                if not chunk:
                    break
                buf += chunk
    return _parse_dns_response_a(buf)


def _query_doh_ips(domain: str, doh_url: str, timeout: float) -> list[str]:
    query_pkt = _build_dns_query_a(domain)
    with httpx2.Client(timeout=timeout, trust_env=False) as client:
        try:
            resp = client.post(
                doh_url,
                content=query_pkt,
                headers={
                    "Content-Type": "application/dns-message",
                    "Accept": "application/dns-message",
                },
            )
            if resp.status_code == 200 and resp.content:
                ips = _parse_dns_response_a(resp.content)
                if ips:
                    return ips
        except Exception:
            pass

        try:
            b64_dns = base64.urlsafe_b64encode(query_pkt).decode("ascii").rstrip("=")
            resp_get = client.get(
                doh_url,
                params={"dns": b64_dns},
                headers={"Accept": "application/dns-message"},
            )
            if resp_get.status_code == 200 and resp_get.content:
                ips = _parse_dns_response_a(resp_get.content)
                if ips:
                    return ips
        except Exception:
            pass

        try:
            resp_json = client.get(
                doh_url,
                params={"name": domain, "type": "A"},
                headers={"Accept": "application/dns-json"},
            )
            if resp_json.status_code == 200 and resp_json.content:
                body = resp_json.json()
                out: list[str] = []
                for ans in (body.get("Answer") or []):
                    if isinstance(ans, dict) and int(ans.get("type") or 0) == 1:
                        cand = str(ans.get("data") or "").strip()
                        try:
                            ip_s = str(ipaddress.IPv4Address(cand))
                            if ip_s not in {"0.0.0.0", "127.0.0.1", "255.255.255.255"} and ip_s not in out:
                                out.append(ip_s)
                        except ValueError:
                            pass
                return out
        except Exception:
            pass
    return []


def _query_udp_dns_ips(domain: str, server: str, timeout: float) -> list[str]:
    if ":" in server:
        ip_str, port_str = server.rsplit(":", 1)
        port = int(port_str) if port_str.isdigit() else 53
    else:
        ip_str, port = server, 53

    pkt = _build_dns_query_a(domain)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.sendto(pkt, (ip_str, port))
        resp, _addr = sock.recvfrom(2048)
    return _parse_dns_response_a(resp)


def _tcp_tls_probe_ip(domain: str, ip: str, timeout: float = 2.0) -> bool:
    """Verify TCP+TLS handshake against a resolved IP using SNI=domain without invoking hooked DNS."""
    key = (domain, ip)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _TLS_OK_CACHE.get(key)
        if cached is not None and (now - cached[0]) < _CACHE_TTL_SEC:
            return cached[1]

    ok = False
    prev_resolving = getattr(_THREAD_STATE, "resolving", False)
    _THREAD_STATE.resolving = True
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((ip, 443), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=domain):
                ok = True
    except Exception:
        ok = False
    finally:
        _THREAD_STATE.resolving = prev_resolving

    with _CACHE_LOCK:
        _TLS_OK_CACHE[key] = (now, ok)
    return ok


def _resolve_auto_smart_dns(
    domain: str,
    *,
    timeout: float = 2.5,
    use_cache: bool = True,
) -> tuple[list[str], str]:
    """Pick the first TLS-verified SmartDNS server from domain-specific AI or Voice pools."""
    dom = (domain or "").strip().lower().rstrip(".")
    if not dom:
        return [], ""

    now = time.monotonic()
    if use_cache:
        with _CACHE_LOCK:
            cached = _DNS_CACHE.get(("auto", dom))
            via_cached = _AUTO_VIA_CACHE.get(dom)
            if cached is not None and (now - cached[0]) < _CACHE_TTL_SEC:
                return list(cached[1]), (via_cached[1] if via_cached else "")

    pool = SMART_DNS_AUTO_VOICE_POOL if dom == "speech.platform.bing.com" else SMART_DNS_AUTO_AI_POOL
    fallback_ips: list[str] = []
    fallback_via = ""
    chosen_ips: list[str] = []
    chosen_via = ""
    probe_timeout = min(2.0, timeout)

    for cand in pool:
        ips = resolve_a_via_smart_dns(dom, cand, timeout=timeout, use_cache=use_cache)
        if not ips:
            continue
        if not fallback_ips:
            fallback_ips, fallback_via = list(ips), cand
        if _tcp_tls_probe_ip(dom, ips[0], timeout=probe_timeout):
            chosen_ips, chosen_via = list(ips), cand
            break

    if not chosen_ips and fallback_ips:
        chosen_ips, chosen_via = fallback_ips, fallback_via

    if chosen_ips:
        with _CACHE_LOCK:
            _DNS_CACHE[("auto", dom)] = (now, list(chosen_ips))
            if chosen_via:
                _AUTO_VIA_CACHE[dom] = (now, chosen_via)
    return chosen_ips, chosen_via


def resolve_a_via_smart_dns(
    domain: str,
    server: str,
    *,
    timeout: float = 2.5,
    use_cache: bool = True,
) -> list[str]:
    """Resolve A (IPv4) records for domain via 'auto', DoH URL, DoT tls://host[:853], or UDP-53."""
    srv = normalize_smart_dns(server)
    dom = (domain or "").strip().lower().rstrip(".")
    if not srv or not dom:
        return []
    if srv == "auto":
        ips, _via = _resolve_auto_smart_dns(dom, timeout=timeout, use_cache=use_cache)
        return ips

    cache_key = (srv, dom)
    now = time.monotonic()
    if use_cache:
        with _CACHE_LOCK:
            cached = _DNS_CACHE.get(cache_key)
            if cached is not None and (now - cached[0]) < _CACHE_TTL_SEC:
                return list(cached[1])

    prev_resolving = getattr(_THREAD_STATE, "resolving", False)
    _THREAD_STATE.resolving = True
    ips: list[str] = []
    try:
        low_srv = srv.lower()
        if low_srv.startswith("tls://"):
            ips = _query_dot_ips(dom, srv, timeout)
        elif low_srv.startswith(("http://", "https://")):
            ips = _query_doh_ips(dom, srv, timeout)
            if not ips:
                dot_host = urlparse(srv).hostname or ""
                if dot_host:
                    try:
                        ips = _query_dot_ips(dom, dot_host, timeout)
                    except Exception:
                        ips = []
        else:
            ips = _query_udp_dns_ips(dom, srv, timeout)
    except Exception:
        ips = []
    finally:
        _THREAD_STATE.resolving = prev_resolving

    if ips:
        with _CACHE_LOCK:
            _DNS_CACHE[cache_key] = (now, list(ips))
    return ips


def _effective_thread_server() -> str:
    ovr = getattr(_THREAD_STATE, "server_override", _UNSET)
    if ovr is not _UNSET:
        return str(ovr or "")
    return _ACTIVE_SERVER


def _smart_dns_getaddrinfo(
    host: Any,
    port: Any,
    family: int = 0,
    sock_type: int = 0,
    proto: int = 0,
    flags: int = 0,
) -> list[Any]:
    if not _in_resolver() and isinstance(host, str) and is_smart_dns_target_host(host):
        server = _effective_thread_server()
        if server:
            ips = resolve_a_via_smart_dns(host, server)
            if ips:
                tgt_family = socket.AF_INET if family in (0, socket.AF_UNSPEC) else family
                try:
                    return _ORIG_GETADDRINFO(ips[0], port, tgt_family, sock_type, proto, flags)
                except OSError:
                    pass
    return _ORIG_GETADDRINFO(host, port, family, sock_type, proto, flags)


def configure_smart_dns(server: str) -> str:
    """Install or remove the scoped AI-only getaddrinfo hook globally."""
    global _ACTIVE_SERVER
    norm = normalize_smart_dns(server)
    with _HOOK_LOCK:
        _ACTIVE_SERVER = norm
        if norm:
            if socket.getaddrinfo is not _smart_dns_getaddrinfo:
                socket.getaddrinfo = _smart_dns_getaddrinfo
        elif getattr(_THREAD_STATE, "server_override", _UNSET) is _UNSET:
            if socket.getaddrinfo is _smart_dns_getaddrinfo:
                socket.getaddrinfo = _ORIG_GETADDRINFO
    return norm


@contextmanager
def smart_dns_override(server: str):
    """Temporarily override SmartDNS server on the current thread (used for live testing)."""
    norm = normalize_smart_dns(server)
    prev_ovr = getattr(_THREAD_STATE, "server_override", _UNSET)
    with _HOOK_LOCK:
        if norm and socket.getaddrinfo is not _smart_dns_getaddrinfo:
            socket.getaddrinfo = _smart_dns_getaddrinfo
    _THREAD_STATE.server_override = norm
    try:
        yield norm
    finally:
        _THREAD_STATE.server_override = prev_ovr
        with _HOOK_LOCK:
            if prev_ovr is _UNSET and not _ACTIVE_SERVER and socket.getaddrinfo is _smart_dns_getaddrinfo:
                socket.getaddrinfo = _ORIG_GETADDRINFO


def probe_smart_dns(
    server: str,
    domain: str = "generativelanguage.googleapis.com",
    *,
    timeout: float = 2.5,
) -> dict[str, Any]:
    """Probe a SmartDNS endpoint cleanly and return resolution latency and IPv4 addresses."""
    norm = normalize_smart_dns(server)
    if not norm:
        return {
            "ok": False,
            "server": "",
            "domain": domain,
            "ips": [],
            "latency_ms": 0,
            "error": "Адрес SmartDNS не задан.",
        }
    t0 = time.perf_counter()
    resolved_via = ""
    if norm == "auto":
        ips, resolved_via = _resolve_auto_smart_dns(domain, timeout=timeout, use_cache=False)
    else:
        ips = resolve_a_via_smart_dns(domain, norm, timeout=timeout, use_cache=False)
    ms = int(round((time.perf_counter() - t0) * 1000))
    if ips:
        out_ok: dict[str, Any] = {
            "ok": True,
            "server": norm,
            "domain": domain,
            "ips": ips,
            "latency_ms": ms,
            "error": "",
        }
        if resolved_via:
            out_ok["resolved_via"] = resolved_via
        return out_ok
    host_lbl = urlparse(norm).netloc or norm
    return {
        "ok": False,
        "server": norm,
        "domain": domain,
        "ips": [],
        "latency_ms": ms,
        "error": f"SmartDNS ({host_lbl}) не вернул IP для {domain}.",
    }
