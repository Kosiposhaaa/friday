"""Level 3 modularization line-count guardrails, smoke tests, and MCP Hub hardening tests."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch

from friday.tools.mcp_hub import McpHubManager

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Level3ModularAndMcpTests(unittest.TestCase):
    def test_monolith_line_count_guardrails(self) -> None:
        limits = {
            PROJECT_ROOT / "friday" / "main.py": 450,
            PROJECT_ROOT / "friday" / "core" / "agent.py": 900,
            PROJECT_ROOT / "friday" / "voice" / "speaker.py": 850,
            PROJECT_ROOT / "friday" / "voice" / "listener.py": 1200,
        }
        for path, max_lines in limits.items():
            line_count = len(path.read_text(encoding="utf-8").splitlines())
            self.assertLess(
                line_count,
                max_lines,
                f"{path.relative_to(PROJECT_ROOT)} grew to {line_count} lines (limit < {max_lines})",
            )

    def test_runtime_context_and_builders_smoke(self) -> None:
        from friday.runtime.bridge_callbacks import build_bridge_callbacks
        from friday.runtime.context import RuntimeContext
        from friday.runtime.event_handlers import build_event_handlers, subscribe_runtime_bus_handlers
        from friday.runtime.voice_turns import build_voice_turn_callbacks

        fake_agent = SimpleNamespace(_current_user_text="hello world", ask=lambda q, **kw: "ok")
        fake_speaker = SimpleNamespace(enabled=False, is_speaking=False, speak=lambda *a, **kw: None)
        args = SimpleNamespace(overlay=False, voice_only=False)
        ctx = RuntimeContext(args=args, agent=fake_agent, speaker=fake_speaker)

        self.assertTrue(ctx.task_is_en("what is the time"))
        voice_cbs = build_voice_turn_callbacks(ctx)
        bridge_cbs = build_bridge_callbacks(ctx)
        ev_handlers = build_event_handlers(ctx)

        self.assertIn("on_voice_utterance", voice_cbs)
        self.assertIn("step_cb", voice_cbs)
        self.assertIn("on_bridge_status", bridge_cbs)
        self.assertIn("on_confirm_open", ev_handlers)

        unsubs = subscribe_runtime_bus_handlers(ctx)
        self.assertTrue(len(unsubs) >= 5)
        for unsub in unsubs:
            unsub()

    def test_speaker_reexports_and_tts_text_compatibility(self) -> None:
        from friday.voice import speaker as spk

        for attr in (
            "_clean_for_speech",
            "_prepare_russian_pronunciation",
            "_split_edge_chunks",
            "_build_edge_comm_kwargs",
            "_SpeechStreamSession",
            "TarsSpeaker",
        ):
            self.assertTrue(hasattr(spk, attr), f"Missing re-export on speaker: {attr}")

        with patch.object(spk, "get_tts_voice", return_value="en-US-JennyNeural"):
            self.assertEqual(spk._resolve_edge_voice(), "en-US-JennyNeural")
            self.assertEqual(spk._resolve_gemini_voice(), "Kore")

        self.assertEqual(spk._clean_for_speech("**Привет** `мир`!"), "Привет мир!")

    def test_mcp_hub_auto_reconnect_and_single_retry_on_call_failure(self) -> None:
        hub = McpHubManager()
        hub._configs = {
            "demo": {"enabled": True, "transport": "stdio", "command": "python", "args": []},
        }

        class _BrokenSession:
            async def call_tool(self, name: str, arguments: dict | None = None):
                raise RuntimeError("transport closed")

        class _HealthySession:
            async def call_tool(self, name: str, arguments: dict | None = None):
                return SimpleNamespace(
                    isError=False,
                    content=[SimpleNamespace(text=f"ok:{name}")],
                )

        hub._live["demo"] = {
            "stack": None,
            "session": _BrokenSession(),
            "tools": [{"name": "ping", "description": "ping"}],
        }

        reconnect_calls: list[bool] = []

        async def _fake_connect_one(server_id: str, *, is_reconnect: bool = False):
            reconnect_calls.append(is_reconnect)
            hub._live[server_id] = {
                "stack": None,
                "session": _HealthySession(),
                "tools": [{"name": "ping", "description": "ping"}],
            }
            h = hub._get_health(server_id)
            h["consecutive_failures"] = 0
            h["last_ok_ts"] = time.time()
            h["next_retry_ts"] = 0.0
            if is_reconnect:
                h["reconnect_count"] += 1
            return {"ok": True, "server_id": server_id, "tools": []}

        with patch.object(hub, "_connect_one", side_effect=_fake_connect_one):
            res = asyncio.run(hub._call_tool_async("demo:ping", {}))

        self.assertEqual(res.get("status"), "ok")
        self.assertEqual(res.get("output"), "ok:ping")
        self.assertEqual(reconnect_calls, [True])
        health = hub._get_health("demo")
        self.assertEqual(health["reconnect_count"], 1)
        self.assertEqual(health["consecutive_failures"], 0)

    def test_mcp_hub_backoff_and_list_installed_health(self) -> None:
        hub = McpHubManager()
        hub._configs = {
            "bad": {"enabled": True, "transport": "unsupported_proto", "title": "Bad MCP"},
        }

        r1 = asyncio.run(hub._connect_one("bad"))
        self.assertFalse(r1.get("ok"))
        h1 = dict(hub._get_health("bad"))
        self.assertEqual(h1["consecutive_failures"], 1)
        self.assertGreater(h1["next_retry_ts"], time.time() - 1.0)
        delay1 = h1["next_retry_ts"] - h1["last_error_ts"]
        self.assertAlmostEqual(delay1, 5.0, delta=0.5)

        r2 = asyncio.run(hub._connect_one("bad"))
        self.assertFalse(r2.get("ok"))
        h2 = dict(hub._get_health("bad"))
        self.assertEqual(h2["consecutive_failures"], 2)
        delay2 = h2["next_retry_ts"] - h2["last_error_ts"]
        self.assertAlmostEqual(delay2, 10.0, delta=0.5)

        with patch.object(hub, "_load_configs", lambda: None):
            installed = hub.list_installed()
        self.assertEqual(installed["count"], 1)
        srv = installed["servers"][0]
        self.assertIn("health", srv)
        self.assertEqual(srv["health"]["consecutive_failures"], 2)
        self.assertIn("reconnect_count", srv["health"])
        self.assertIn("next_retry_ts", srv["health"])

    def test_no_global_ctypes_windll_in_friday(self) -> None:
        offenders: list[str] = []
        for py_path in sorted((PROJECT_ROOT / "friday").rglob("*.py")):
            if "ctypes.windll" in py_path.read_text(encoding="utf-8", errors="ignore"):
                offenders.append(str(py_path.relative_to(PROJECT_ROOT)))
        self.assertEqual(offenders, [], f"Global ctypes.windll found in: {offenders}")

    def test_stage2_integration_monoliths_are_modular(self) -> None:
        import importlib

        targets = [
            PROJECT_ROOT / "friday" / "tools" / "site_recipes.py",
            PROJECT_ROOT / "friday" / "tools" / "windows_manager.py",
            PROJECT_ROOT / "friday" / "tools" / "ui_inspector.py",
            PROJECT_ROOT / "friday" / "tools" / "tg_call.py",
            PROJECT_ROOT / "friday" / "tools" / "ayugram_bridge.py",
            PROJECT_ROOT / "friday" / "voice" / "voiceprint.py",
            PROJECT_ROOT / "friday" / "voice" / "voiceprint_session.py",
        ]
        for path in targets:
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertLess(len(lines), 850, f"{path.name} exceeded 850 lines ({len(lines)})")

        submodules = [
            "friday.tools.site_recipes_dom",
            "friday.tools.site_watch_progress",
            "friday.tools.windows_launcher",
            "friday.tools.windows_media_ui",
            "friday.tools.ui_target_finder",
            "friday.tools.ui_som",
            "friday.tools.tg_call_audio",
            "friday.tools.tg_call_relay",
            "friday.tools.tg_call_session",
            "friday.tools.ayugram_away",
            "friday.tools.ayugram_auth",
            "friday.tools.ayugram_incoming",
            "friday.tools.ayugram_messaging",
            "friday.voice.voiceprint_session",
        ]
        for mod_name in submodules:
            mod = importlib.import_module(mod_name)
            self.assertIsNotNone(mod)

        from friday.voice.voiceprint import WIZARD_STEPS, VoiceprintEngine, WebVoiceprintSession
        from friday.voice.voiceprint_session import WebVoiceprintSession as SessionCls

        self.assertIs(WebVoiceprintSession, SessionCls)
        self.assertTrue(len(WIZARD_STEPS) >= 3)
        self.assertIsNotNone(VoiceprintEngine)


if __name__ == "__main__":
    unittest.main()
