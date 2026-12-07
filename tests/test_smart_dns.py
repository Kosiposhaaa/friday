"""Tests for scoped AI-only SmartDNS resolver, socket hook, NetworkPolicy, and UI wiring."""

from __future__ import annotations

import os
import socket
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _build_fake_dns_a_response(domain: str, ip_str: str, tx_id: int = 0x1234) -> bytes:
    """Build a genuine RFC 1035 DNS response packet with 0xC0 0x0C name compression pointer."""
    from friday.smart_dns import _build_dns_query_a

    q = _build_dns_query_a(domain, tx_id=tx_id)
    # Header with QR=1, RD=1, RA=1, QDCOUNT=1, ANCOUNT=1
    hdr = struct.pack("!HHHHHH", tx_id, 0x8180, 1, 1, 0, 0)
    question = q[12:]
    # Pointer to name at offset 12 (0xC00C), TYPE=1, CLASS=1, TTL=120, RDLENGTH=4, RDATA=IPv4
    answer = struct.pack("!HHHIH", 0xC00C, 1, 1, 120, 4) + socket.inet_aton(ip_str)
    return hdr + question + answer


class SmartDnsTests(unittest.TestCase):
    def setUp(self) -> None:
        from friday import network, smart_dns

        network.invalidate_network_cache()
        smart_dns.configure_smart_dns("")

    def tearDown(self) -> None:
        from friday import smart_dns

        smart_dns.configure_smart_dns("")

    def test_normalization_and_ai_domain_allowlist(self) -> None:
        from friday.smart_dns import is_smart_dns_target_host, normalize_smart_dns

        self.assertEqual(normalize_smart_dns(""), "")
        self.assertEqual(normalize_smart_dns("off"), "")
        self.assertEqual(normalize_smart_dns("auto"), "auto")
        self.assertEqual(normalize_smart_dns("AUTO"), "auto")
        self.assertEqual(normalize_smart_dns("https://dns.comss.one/dns-query"), "https://dns.comss.one/dns-query")
        self.assertEqual(normalize_smart_dns("https://cf.dns-ai.ru/dns-query"), "https://cf.dns-ai.ru/dns-query")
        self.assertEqual(normalize_smart_dns("tls://dns.malw.link"), "tls://dns.malw.link")
        self.assertEqual(normalize_smart_dns("dns.comss.one"), "https://dns.comss.one/dns-query")
        self.assertEqual(normalize_smart_dns("176.99.11.77"), "176.99.11.77")
        self.assertEqual(normalize_smart_dns("176.99.11.77:5353"), "176.99.11.77:5353")

        self.assertTrue(is_smart_dns_target_host("generativelanguage.googleapis.com"))
        self.assertTrue(is_smart_dns_target_host("GENERATIVELANGUAGE.GOOGLEAPIS.COM."))
        self.assertTrue(is_smart_dns_target_host("api.groq.com"))
        self.assertTrue(is_smart_dns_target_host("openrouter.ai"))
        self.assertTrue(is_smart_dns_target_host("speech.platform.bing.com"))
        self.assertTrue(is_smart_dns_target_host("api.fish.audio"))
        self.assertFalse(is_smart_dns_target_host("localhost"))
        self.assertFalse(is_smart_dns_target_host("127.0.0.1"))
        self.assertFalse(is_smart_dns_target_host("api.telegram.org"))
        self.assertFalse(is_smart_dns_target_host("youtube.com"))

    def test_dot_resolver_doh_to_dot_fallback_and_zero_ip_filter(self) -> None:
        from friday import smart_dns

        # 0.0.0.0 (blocked stub like xbox-dns.ru) must be filtered out
        zero_pkt = _build_fake_dns_a_response("generativelanguage.googleapis.com", "0.0.0.0")
        self.assertEqual(smart_dns._parse_dns_response_a(zero_pkt), [])

        valid_pkt = _build_fake_dns_a_response("generativelanguage.googleapis.com", "48.102.233.174")
        framed_resp = struct.pack("!H", len(valid_pkt)) + valid_pkt

        class _FakeTlsSock:
            def __init__(self) -> None:
                self._pos = 0

            def settimeout(self, _t: float) -> None:
                return

            def sendall(self, _data: bytes) -> None:
                return

            def recv(self, n: int) -> bytes:
                chunk = framed_resp[self._pos : self._pos + n]
                self._pos += len(chunk)
                return chunk

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class _FakeSslCtx:
            def wrap_socket(self, _raw, server_hostname=None):
                return _FakeTlsSock()

        class _FakeRawSock:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with (
            patch.object(smart_dns.socket, "create_connection", return_value=_FakeRawSock()),
            patch.object(smart_dns.ssl, "create_default_context", return_value=_FakeSslCtx()),
        ):
            dot_ips = smart_dns.resolve_a_via_smart_dns("generativelanguage.googleapis.com", "tls://dns.malw.link", use_cache=False)
            self.assertEqual(dot_ips, ["48.102.233.174"])

            # DoH returns empty -> automatic DoT fallback on same host succeeds!
            with patch.object(smart_dns, "_query_doh_ips", return_value=[]):
                fb_ips = smart_dns.resolve_a_via_smart_dns("generativelanguage.googleapis.com", "https://dns.malw.link/dns-query", use_cache=False)
                self.assertEqual(fb_ips, ["48.102.233.174"])

    def test_dns_wire_roundtrip_and_doh_json_fallback_and_cache(self) -> None:
        from friday import smart_dns

        pkt = _build_fake_dns_a_response("generativelanguage.googleapis.com", "203.0.113.42")
        ips = smart_dns._parse_dns_response_a(pkt)
        self.assertEqual(ips, ["203.0.113.42"])

        calls = {"post": 0, "get": 0}

        class _FakeClient:
            def __init__(self, **_kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def post(self, url, **_kw):
                calls["post"] += 1
                if calls["post"] == 1:
                    return SimpleNamespace(status_code=200, content=pkt)
                return SimpleNamespace(status_code=415, content=b"")

            def get(self, url, **_kw):
                calls["get"] += 1
                return SimpleNamespace(
                    status_code=200,
                    content=b'{"Answer":[{"type":1,"data":"198.51.100.77"}]}',
                    json=lambda: {"Answer": [{"type": 1, "data": "198.51.100.77"}]},
                )

        with patch.object(smart_dns.httpx2, "Client", _FakeClient):
            res1 = smart_dns.resolve_a_via_smart_dns("generativelanguage.googleapis.com", "https://dns.example/dns-query")
            self.assertEqual(res1, ["203.0.113.42"])
            # Cached second call must not hit network
            res2 = smart_dns.resolve_a_via_smart_dns("generativelanguage.googleapis.com", "https://dns.example/dns-query")
            self.assertEqual(res2, ["203.0.113.42"])
            self.assertEqual(calls["post"], 1)

            # Invalidate cache + wire 415 -> falls back cleanly to DoH JSON
            smart_dns.invalidate_smart_dns_cache()
            res3 = smart_dns.resolve_a_via_smart_dns("api.groq.com", "https://dns.example/dns-query")
            self.assertEqual(res3, ["198.51.100.77"])
            self.assertEqual(calls["get"], 2)

    def test_selective_getaddrinfo_hook_only_touches_ai_hosts(self) -> None:
        from friday import smart_dns

        seen_orig: list[str] = []

        def _fake_orig(host, port, family=0, sock_type=0, proto=0, flags=0):
            seen_orig.append(str(host))
            ip = str(host) if str(host).replace(".", "").isdigit() else "127.0.0.1"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, int(port or 443)))]

        with (
            patch.object(smart_dns, "_ORIG_GETADDRINFO", side_effect=_fake_orig),
            patch.object(smart_dns, "resolve_a_via_smart_dns", return_value=["198.51.100.99"]),
        ):
            with smart_dns.smart_dns_override("https://dns.comss.one/dns-query"):
                ai_res = socket.getaddrinfo("generativelanguage.googleapis.com", 443)
                tg_res = socket.getaddrinfo("api.telegram.org", 443)
                loc_res = socket.getaddrinfo("localhost", 11434)

        self.assertEqual(ai_res[0][4][0], "198.51.100.99")
        self.assertIn("198.51.100.99", seen_orig)
        self.assertIn("api.telegram.org", seen_orig)
        self.assertIn("localhost", seen_orig)
        self.assertEqual(tg_res[0][4][0], "127.0.0.1")
        self.assertEqual(loc_res[0][4][0], "127.0.0.1")
        # Hook cleanly uninstalled after exiting context
        self.assertIsNot(socket.getaddrinfo, smart_dns._smart_dns_getaddrinfo)

    def test_config_network_policy_and_routes_for_smartdns(self) -> None:
        import httpx2
        import friday.config as cfg_pkg
        from friday.config import base as cfg_base
        from friday.config import llm as cfg_llm
        from friday import network, smart_dns
        from friday.ui.panel_routes import state_settings

        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("", encoding="utf-8")
            with (
                patch.object(cfg_pkg, "ENV_PATH", env_file),
                patch.object(cfg_base, "ENV_PATH", env_file),
                patch.dict(os.environ, {}, clear=False),
            ):
                os.environ.pop("FRIDAY_NET_MODE", None)
                os.environ.pop("FRIDAY_SMART_DNS", None)
                cfg_llm.save_net_mode("smartdns")
                cfg_llm.save_smart_dns("https://dns.comss.one/dns-query")
                self.assertEqual(cfg_llm.get_net_mode(), "smartdns")
                self.assertEqual(cfg_llm.get_smart_dns(), "https://dns.comss.one/dns-query")

                self.assertEqual(network.resolve_effective_proxy("https://generativelanguage.googleapis.com/"), "")
                snap = network.get_network_status_snapshot()
                self.assertEqual(snap["net_mode"], "smartdns")
                self.assertEqual(snap["source"], "smartdns")
                self.assertEqual(snap["configured_smart_dns"], "https://dns.comss.one/dns-query")

        # Onboarding test_key respects smartdns override and disables proxy
        captured_kwargs: list[dict] = []

        class _FakeClient:
            def __init__(self, **kwargs):
                captured_kwargs.append(kwargs)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def get(self, _url, **_kw):
                return SimpleNamespace(
                    status_code=200,
                    content=b'{"models":[{"name":"m1"}]}',
                    text="",
                    json=lambda: {"models": [{"name": "m1"}]},
                )

        with (
            patch.object(httpx2, "Client", _FakeClient),
            patch.object(smart_dns, "resolve_a_via_smart_dns", return_value=["198.51.100.55"]),
        ):
            res = state_settings.handle_post(
                SimpleNamespace(voice=None, agent=None, speaker=None),
                "/api/onboarding/test_key",
                {
                    "provider": "gemini",
                    "api_key": "AIza-test",
                    "net_mode": "smartdns",
                    "smart_dns": "https://dns.comss.one/dns-query",
                    "proxy": "socks5://127.0.0.1:10808",
                },
            )
        self.assertTrue(res["ok"])
        self.assertNotIn("proxy", captured_kwargs[-1])

    def test_panel_html_contains_smartdns_and_network_mode_controls(self) -> None:
        html = (PROJECT_ROOT / "friday" / "ui" / "static" / "panel.html").read_text(encoding="utf-8")
        css = (PROJECT_ROOT / "friday" / "ui" / "static" / "css" / "sections.css").read_text(encoding="utf-8")
        iss = (PROJECT_ROOT / "scripts" / "friday_setup.iss").read_text(encoding="utf-8")
        for marker in (
            'value="smartdns"',
            'id="smartDnsBox"',
            'id="smart_dns"',
            'id="obSmartDnsBox"',
            'id="ob_smart_dns"',
            'data-ob-net="smartdns"',
            "applySmartDnsPreset('auto')",
            "obApplySmartDnsPreset('auto')",
            "https://cf.dns-ai.ru/dns-query",
            "tls://dns.malw.link",
            "https://dns.dns-ai.ru/dns-query",
            "ob-head pywebview-drag-region",
        ):
            self.assertIn(marker, html)
        self.assertNotIn("176.99.11.77", html)
        self.assertNotIn("if(event.target===this) closeOnboardingWizard", html)
        self.assertIn("z-index: 185;", css)
        self.assertIn("CloseApplications=force", iss)
        self.assertIn("CurUninstallStepChanged", iss)

    def test_auto_smart_dns_selects_tls_verified_server_per_domain(self) -> None:
        from friday import smart_dns

        smart_dns.invalidate_smart_dns_cache()
        calls: list[tuple[str, str]] = []

        def _fake_resolve(dom: str, srv: str, *, timeout: float = 2.5, use_cache: bool = True):
            if srv == "auto":
                return smart_dns._resolve_auto_smart_dns(dom, timeout=timeout, use_cache=use_cache)[0]
            calls.append((dom, srv))
            if dom == "speech.platform.bing.com":
                if "comss" in srv:
                    return ["45.114.60.100"]
                return ["150.171.27.10"]
            if "cf.dns-ai.ru" in srv:
                return ["31.31.207.68"]
            if "dns.dns-ai.ru" in srv:
                return []
            return ["142.251.155.2"]

        def _fake_tls(dom: str, ip: str, timeout: float = 2.0) -> bool:
            # Simulate direct MS IP failing TLS while Comss & CF succeed
            return ip != "150.171.27.10"

        with (
            patch.object(smart_dns, "resolve_a_via_smart_dns", side_effect=_fake_resolve),
            patch.object(smart_dns, "_tcp_tls_probe_ip", side_effect=_fake_tls),
        ):
            ai_ips, ai_via = smart_dns._resolve_auto_smart_dns("generativelanguage.googleapis.com", use_cache=False)
            voice_ips, voice_via = smart_dns._resolve_auto_smart_dns("speech.platform.bing.com", use_cache=False)
            pr = smart_dns.probe_smart_dns("auto", domain="speech.platform.bing.com")

        self.assertEqual(ai_ips, ["31.31.207.68"])
        self.assertEqual(ai_via, "https://cf.dns-ai.ru/dns-query")
        self.assertEqual(voice_ips, ["45.114.60.100"])
        self.assertEqual(voice_via, "https://dns.comss.one/dns-query")
        self.assertTrue(pr["ok"])
        self.assertEqual(pr["resolved_via"], "https://dns.comss.one/dns-query")
        self.assertTrue(any(c[0] == "speech.platform.bing.com" and "comss" in c[1] for c in calls))


if __name__ == "__main__":
    unittest.main()
