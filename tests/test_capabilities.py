"""Stage 6 tests: dynamic capabilities registry, fast-route, tool action, API & card UI."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


class CapabilitiesTests(unittest.TestCase):
    def test_capabilities_snapshot_reflects_live_pc_state_and_plugins(self) -> None:
        from friday.core.capabilities import get_capabilities_snapshot
        from friday.core.plugin_manager import reset_plugin_manager_for_tests, set_plugin_enabled

        with tempfile.TemporaryDirectory() as td:
            reset_plugin_manager_for_tests(Path(td) / "plugins_state.json")
            try:
                fake_plugins = [
                    {"id": "browser_bridge", "enabled": True, "is_external": False},
                    {"id": "desktop_scenes", "enabled": True, "is_external": False},
                    {"id": "macro_recorder", "enabled": True, "is_external": False},
                    {"id": "local_recall", "enabled": False, "is_external": False},
                    {"id": "cron_subagents", "enabled": True, "is_external": False},
                    {"id": "ayugram", "enabled": False, "is_external": False},
                    {"id": "phone_bot", "enabled": True, "is_external": False},
                    {"id": "google_workspace", "enabled": False, "is_external": False},
                    {"id": "imap_mail", "enabled": False, "is_external": False},
                    {"id": "mcp_hub", "enabled": True, "is_external": False},
                    {
                        "id": "demo_weather",
                        "enabled": True,
                        "is_external": True,
                        "name_ru": "Погода Плюс",
                        "name_en": "Weather Plus",
                        "description_ru": "Прогноз на неделю.",
                        "description_en": "Weekly weather forecast.",
                    },
                ]
                with (
                    patch("friday.core.plugin_manager.list_plugins_status", return_value=fake_plugins),
                    patch("friday.tools.browser_bridge.is_bridge_connected", return_value=False),
                    patch("friday.tools.spicetify_bridge.is_spicetify_connected", return_value=False),
                    patch("friday.config.get_telegram_api_id", return_value=0),
                    patch("friday.config.get_telegram_api_hash", return_value=""),
                    patch("friday.config.get_telegram_bot_token", return_value=""),
                    patch("friday.core.tools_facade.is_google_mail_configured", return_value=False),
                ):
                    snap = get_capabilities_snapshot(lang="ru", include_disabled=False)
                    by_id = {c["id"]: c for c in snap["categories"]}
                    self.assertNotIn("local_recall", by_id)
                    self.assertNotIn("ayugram", by_id)
                    self.assertEqual(by_id["browser"]["status"], "setup_needed")
                    self.assertIn("ext:demo_weather", by_id)
                    self.assertEqual(by_id["ext:demo_weather"]["title"], "Погода Плюс")

                with (
                    patch("friday.tools.browser_bridge.is_bridge_connected", return_value=True),
                    patch("friday.tools.spicetify_bridge.is_spicetify_connected", return_value=True),
                    patch("friday.config.get_telegram_api_id", return_value=12345),
                    patch("friday.config.get_telegram_api_hash", return_value="hash123"),
                    patch("friday.config.get_telegram_bot_token", return_value="bot:tok"),
                ):
                    set_plugin_enabled("ayugram", True)
                    snap2 = get_capabilities_snapshot(lang="en", include_disabled=True)
                    by_id2 = {c["id"]: c for c in snap2["categories"]}
                    self.assertEqual(by_id2["browser"]["status"], "ready")
                    self.assertEqual(by_id2["ayugram"]["status"], "ready")
                    self.assertEqual(by_id2["phone_bot"]["status"], "ready")
            finally:
                reset_plugin_manager_for_tests(None)

    def test_fast_route_capabilities_zero_tokens_and_bypasses_detailed_requests(self) -> None:
        from friday.core import fast_router as fr
        from friday.core.capabilities import consume_pending_ui_card

        for phrase in (
            "что ты умеешь?",
            "какие у тебя команды",
            "помощь",
            "what can you do",
        ):
            consume_pending_ui_card()
            reply = fr.try_fast_route(phrase)
            self.assertIsInstance(reply, str, msg=f"Expected fast_route match for {phrase!r}")
            self.assertTrue(len(reply) > 10)
            card = consume_pending_ui_card()
            self.assertIsNotNone(card)
            self.assertEqual(card["type"], "capabilities")

        for bypass_phrase in (
            "сделай html страницу о том что ты умеешь",
            "расскажи подробно про свои возможности с браузером",
        ):
            consume_pending_ui_card()
            reply = fr.try_fast_route(bypass_phrase)
            self.assertIsNone(reply, msg=f"Expected LLM bypass for {bypass_phrase!r}")
            self.assertIsNone(consume_pending_ui_card())

    def test_system_capabilities_tool_and_anti_hallucination_blacklist(self) -> None:
        from friday.core import agent as ag_mod
        from friday.core import agent_llm
        from friday.core import tool_specs
        from friday.core import tools_facade
        from friday.core.capabilities import consume_pending_ui_card

        consume_pending_ui_card()
        res = tools_facade.system("capabilities")
        self.assertEqual(res.get("status"), "ok")
        self.assertGreaterEqual(res.get("ready_count", 0), 2)
        self.assertTrue(isinstance(res.get("categories"), list))
        card = consume_pending_ui_card()
        self.assertIsNotNone(card)
        self.assertEqual(card["type"], "capabilities")

        schemas = tool_specs.build_openai_tools_schema(tools_facade.get_active_facade_tools())
        sys_schema = next(s for s in schemas if s["function"]["name"] == "system")
        self.assertIn("capabilities", sys_schema["function"]["parameters"]["properties"]["action"]["enum"])
        self.assertIn("capabilities", ag_mod._READ_ONLY_ACTIONS)

        self.assertFalse(agent_llm.is_pure_knowledge_or_chat_query("расскажи подробно про свои фичи"))
        self.assertFalse(agent_llm.is_pure_knowledge_or_chat_query("what are your capabilities"))

    def test_api_capabilities_endpoint_and_js_card_renderer(self) -> None:
        from friday.ui.panel_routes import dispatch_get
        from friday.ui.web_panel import _build_panel_js_bundle

        res = dispatch_get(object(), "/api/capabilities", {"lang": ["en"]})
        self.assertIsNotNone(res)
        self.assertTrue(res["ok"])
        self.assertEqual(res["lang"], "en")
        self.assertEqual(res["card"]["type"], "capabilities")

        bundle = _build_panel_js_bundle().decode("utf-8")
        self.assertIn("function _renderCapabilitiesCard(card)", bundle)
        self.assertIn("addEventListener('click'", bundle)


if __name__ == "__main__":
    unittest.main()
