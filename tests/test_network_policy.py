"""Tests for Stage 2 NetworkPolicy (auto / proxy / direct), Win Registry proxy parsing, and protocol factories."""

from __future__ import annotations

import asyncio
import os
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


class NetworkPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        import friday.network as net

        net.invalidate_network_cache()

    def test_clean_defaults_and_backward_compat_net_mode(self) -> None:
        import friday.config as cfg_pkg
        from friday.config import base as cfg_base
        from friday.config import llm as cfg_llm

        self.assertEqual(cfg_base.DEFAULT_PROXY_URL, "")

        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("", encoding="utf-8")
            with (
                patch.object(cfg_pkg, "ENV_PATH", env_file),
                patch.object(cfg_base, "ENV_PATH", env_file),
                patch.dict(os.environ, {}, clear=False),
            ):
                os.environ.pop("FRIDAY_PROXY", None)
                os.environ.pop("FRIDAY_NET_MODE", None)
                self.assertEqual(cfg_llm.get_proxy_url(), "")
                self.assertEqual(cfg_llm.get_net_mode(), "auto")

                # Existing user with explicit FRIDAY_PROXY and no FRIDAY_NET_MODE stays in proxy mode
                env_file.write_text("FRIDAY_PROXY=socks5://127.0.0.1:1082\n", encoding="utf-8")
                self.assertEqual(cfg_llm.get_net_mode(), "proxy")
                self.assertEqual(cfg_llm.get_proxy_url(), "socks5://127.0.0.1:1082")

                # New save_api_key writes auto mode and empty proxy, not dead 127.0.0.1:1080
                fresh_env = Path(tmp) / "fresh.env"
                with (
                    patch.object(cfg_pkg, "ENV_PATH", fresh_env),
                    patch.object(cfg_base, "ENV_PATH", fresh_env),
                ):
                    os.environ.pop("FRIDAY_PROXY", None)
                    os.environ.pop("FRIDAY_NET_MODE", None)
                    cfg_llm.save_api_key("AIza-new")
                    txt = fresh_env.read_text(encoding="utf-8")
                    self.assertIn("FRIDAY_NET_MODE=auto", txt)
                    self.assertIn("FRIDAY_PROXY=\n", txt)
                    self.assertNotIn("127.0.0.1:1080", txt)
                    self.assertNotIn("FRIDAY_HOTKEY", txt)

    def test_is_bypass_url_localhost_and_lan_toggle(self) -> None:
        import friday.network as net

        with patch.object(net, "is_proxy_bypass_lan", return_value=True):
            self.assertTrue(net.is_bypass_url("http://127.0.0.1:11434/v1"))
            self.assertTrue(net.is_bypass_url("http://localhost:18766/api/state"))
            self.assertTrue(net.is_bypass_url("http://[::1]:11434/"))
            self.assertTrue(net.is_bypass_url("http://0.0.0.0:8080/"))
            self.assertTrue(net.is_bypass_url("http://192.168.1.50:11434/v1"))
            self.assertTrue(net.is_bypass_url("http://10.0.0.5:8000/"))
            self.assertFalse(net.is_bypass_url("https://api.openai.com/v1"))

        with patch.object(net, "is_proxy_bypass_lan", return_value=False):
            self.assertTrue(net.is_bypass_url("http://127.0.0.1:11434/v1"))
            self.assertFalse(net.is_bypass_url("http://192.168.1.50:11434/v1"))

    def test_windows_registry_proxy_fixes_socks_and_dead_port_fallback(self) -> None:
        import friday.network as net

        # Open port with socks=127.0.0.1:10808 -> maps to socks5:// (NOT socks4://!)
        with (
            patch.object(net, "get_net_mode", return_value="auto"),
            patch.object(
                net,
                "_read_windows_registry_proxy",
                return_value={"enable": 1, "server": "socks=127.0.0.1:10808", "override": "<local>"},
            ),
            patch.object(net, "_is_port_open", return_value=True),
        ):
            net.invalidate_network_cache()
            px = net.resolve_effective_proxy("https://api.telegram.org/")
            self.assertEqual(px, "socks5://127.0.0.1:10808")

        # Dead/stale port in Windows Registry -> gracefully falls back to direct ""
        with (
            patch.object(net, "get_net_mode", return_value="auto"),
            patch.object(
                net,
                "_read_windows_registry_proxy",
                return_value={"enable": 1, "server": "socks=127.0.0.1:10808", "override": ""},
            ),
            patch.object(net, "_is_port_open", return_value=False),
            patch.object(net, "_STARTUP_ENV_PROXY", ""),
        ):
            net.invalidate_network_cache()
            px_dead = net.resolve_effective_proxy("https://api.telegram.org/")
            self.assertEqual(px_dead, "")
            snap = net.get_network_status_snapshot()
            self.assertEqual(snap["source"], "windows_unreachable_fallback")

        # Multi-protocol ProxyServer string prefers https/http for HTTP and keeps socks5 for telethon
        with (
            patch.object(net, "get_net_mode", return_value="auto"),
            patch.object(
                net,
                "_read_windows_registry_proxy",
                return_value={
                    "enable": 1,
                    "server": "http=127.0.0.1:10809;https=127.0.0.1:10809;socks=127.0.0.1:10808",
                    "override": "",
                },
            ),
            patch.object(net, "_is_port_open", return_value=True),
        ):
            net.invalidate_network_cache()
            self.assertEqual(net.resolve_effective_proxy("https://api.openai.com/v1"), "http://127.0.0.1:10809")
            self.assertEqual(
                net.resolve_effective_proxy("https://api.telegram.org/", protocol="telethon"),
                "socks5://127.0.0.1:10808",
            )

    def test_modes_direct_proxy_and_trust_env_false(self) -> None:
        import friday.network as net

        # Direct ignores Windows System Proxy completely and always disables trust_env
        with (
            patch.object(net, "get_net_mode", return_value="direct"),
            patch.object(net, "get_proxy_url", return_value="socks5://127.0.0.1:10808"),
            patch.object(
                net,
                "_read_windows_registry_proxy",
                return_value={"enable": 1, "server": "http=127.0.0.1:7890", "override": ""},
            ),
        ):
            net.invalidate_network_cache()
            self.assertEqual(net.resolve_effective_proxy("https://generativelanguage.googleapis.com/"), "")
            self.assertEqual(
                net.get_httpx_client_kwargs("https://generativelanguage.googleapis.com/"),
                {"trust_env": False},
            )

        # Proxy mode routes external URLs through proxy, but bypasses localhost Ollama
        with (
            patch.object(net, "get_net_mode", return_value="proxy"),
            patch.object(net, "get_proxy_url", return_value="socks5://user:p%40ss@127.0.0.1:10808"),
            patch.object(net, "ensure_local_proxy_running", return_value=True),
            patch.object(net, "is_proxy_bypass_lan", return_value=True),
        ):
            ext_kw = net.get_httpx_client_kwargs("https://api.groq.com/openai/v1")
            loc_kw = net.get_httpx_client_kwargs("http://127.0.0.1:11434/v1")
            self.assertEqual(
                ext_kw,
                {"trust_env": False, "proxy": "socks5://user:p%40ss@127.0.0.1:10808"},
            )
            self.assertEqual(loc_kw, {"trust_env": False})

    def test_protocol_factories_and_clean_subprocess_env(self) -> None:
        import friday.network as net

        with (
            patch.object(net, "get_net_mode", return_value="proxy"),
            patch.object(net, "get_proxy_url", return_value="socks5://alice:s%23cret@10.20.30.40:1080"),
            patch.object(net, "ensure_local_proxy_running", return_value=True),
            patch.object(net, "is_proxy_bypass_lan", return_value=True),
        ):
            # Telethon preserves credentials and sets rdns=True
            tg_px = net.build_telethon_proxy()
            self.assertIsNotNone(tg_px)
            self.assertEqual(tg_px["addr"], "10.20.30.40")
            self.assertEqual(tg_px["port"], 1080)
            self.assertEqual(tg_px["username"], "alice")
            self.assertEqual(tg_px["password"], "s#cret")
            self.assertTrue(tg_px["rdns"])

            # httplib2 preserves proxy_user & proxy_pass and rdns=True
            http2_obj = net.build_httplib2_http(timeout=15)
            self.assertIsNotNone(http2_obj.proxy_info)
            self.assertEqual(http2_obj.proxy_info.proxy_user, "alice")
            self.assertEqual(http2_obj.proxy_info.proxy_pass, "s#cret")
            self.assertTrue(http2_obj.proxy_info.proxy_rdns)

            # aiohttp_socks handles socks5h:// without error and sets rdns=True inside active loop
            async def _build_aio() -> dict:
                return net.build_aiohttp_kwargs(
                    "https://speech.platform.bing.com/",
                    proxy_override="socks5h://127.0.0.1:10808",
                )

            aio_kw = asyncio.run(_build_aio())
            self.assertFalse(aio_kw["trust_env"])
            self.assertIn("connector", aio_kw)
            self.assertTrue(aio_kw["connector"]._rdns)

            async def _close_conn() -> None:
                await aio_kw["connector"].close()

            asyncio.run(_close_conn())

        # Clean subprocess env strips all proxy vars and keeps NO_PROXY
        with patch.dict(
            os.environ,
            {
                "HTTP_PROXY": "socks5://127.0.0.1:1080",
                "http_proxy": "socks5://127.0.0.1:1080",
                "HTTPS_PROXY": "socks5://127.0.0.1:1080",
                "ALL_PROXY": "socks5://127.0.0.1:1080",
            },
            clear=False,
        ):
            sub_env = net.build_clean_subprocess_env({"CUSTOM_VAR": "1"})
            for v in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
                self.assertNotIn(v, sub_env)
            self.assertIn("127.0.0.1", sub_env["NO_PROXY"])
            self.assertIn("127.0.0.1", sub_env["no_proxy"])
            self.assertEqual(sub_env["CUSTOM_VAR"], "1")

    def test_network_diagnostics_route(self) -> None:
        import httpx2
        from friday.ui.panel_routes import state_settings

        panel_stub = SimpleNamespace(voice=None, agent=None, speaker=None)

        class _FakeDiagClient:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url, **kwargs):
                return SimpleNamespace(status_code=204, text="")

        with (
            patch.object(httpx2, "Client", _FakeDiagClient),
            patch("friday.config.get_llm_provider", return_value="gemini"),
        ):
            res = state_settings.handle_post(
                panel_stub,
                "/api/network/test",
                {"net_mode": "direct", "proxy": ""},
            )
        self.assertTrue(res["ok"])
        self.assertEqual(res["net_mode"], "direct")
        self.assertEqual(len(res["checks"]), 3)


if __name__ == "__main__":
    unittest.main()
