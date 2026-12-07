"""Tests for Friday modular PluginManager, lifecycles, gating, prompts, routes & profiles."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from friday.core import fast_router, tools_facade
from friday.core.agent_prompts import (
    SYSTEM_PROMPT,
    SYSTEM_PROMPT_EN,
    filter_system_prompt_for_plugins,
)
from friday.core.plugin_manager import (
    PLUGIN_CATALOG,
    PLUGIN_CATEGORIES,
    PLUGIN_PROFILES,
    apply_plugin_profile,
    detect_active_profile,
    disabled_plugin_error,
    is_plugin_enabled,
    list_plugins_status,
    reset_plugin_manager_for_tests,
    set_plugin_enabled,
)
from friday.ui.panel_routes import dispatch_get, dispatch_post


class PluginManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_path = Path(self._tmp.name) / "plugins_state.json"
        self.pm = reset_plugin_manager_for_tests(self.state_path)

    def tearDown(self) -> None:
        reset_plugin_manager_for_tests(None)
        self._tmp.cleanup()

    def test_catalog_integrity_and_default_enabled(self) -> None:
        ids = [spec.id for spec in PLUGIN_CATALOG]
        self.assertEqual(len(ids), 15)
        self.assertEqual(len(ids), len(set(ids)))

        valid_cats = {c["id"] for c in PLUGIN_CATEGORIES}
        for spec in PLUGIN_CATALOG:
            self.assertIn(spec.category, valid_cats)
            for dep in spec.depends_on:
                self.assertIn(dep, ids)
            self.assertTrue(is_plugin_enabled(spec.id))

        self.assertEqual(len(PLUGIN_PROFILES), 3)
        self.assertEqual(detect_active_profile(), "full")
        self.assertTrue(is_plugin_enabled("unknown_future_plugin"))

    def test_persistence_round_trip_and_dependency_cascade(self) -> None:
        res_off = set_plugin_enabled("ayugram", False)
        self.assertTrue(res_off["ok"])
        self.assertFalse(is_plugin_enabled("ayugram"))
        # Dependent tg_calls must cascade-disable cleanly
        self.assertFalse(is_plugin_enabled("tg_calls"))
        self.assertIn("tg_calls", res_off["changed"])
        self.assertIn("ayugram", res_off["changed"])
        self.assertTrue(self.state_path.exists())

        saved = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertFalse(saved["enabled"]["ayugram"])
        self.assertFalse(saved["enabled"]["tg_calls"])

        # Re-create manager from the same file to verify persistence
        pm2 = reset_plugin_manager_for_tests(self.state_path)
        self.assertFalse(pm2.is_enabled("ayugram"))
        self.assertFalse(pm2.is_enabled("tg_calls"))

        # Enabling tg_calls must auto-enable dependency ayugram
        res_on = set_plugin_enabled("tg_calls", True)
        self.assertTrue(res_on["ok"])
        self.assertTrue(is_plugin_enabled("ayugram"))
        self.assertTrue(is_plugin_enabled("tg_calls"))

        # Disabling browser_bridge must cascade-disable site_recipes
        res_br = set_plugin_enabled("browser_bridge", False)
        self.assertTrue(res_br["ok"])
        self.assertFalse(is_plugin_enabled("browser_bridge"))
        self.assertFalse(is_plugin_enabled("site_recipes"))

    def test_lifecycle_order_hot_toggle_and_error_isolation(self) -> None:
        calls: list[str] = []

        def _ok_start(name: str) -> None:
            calls.append(f"start:{name}")

        def _ok_stop(name: str) -> None:
            calls.append(f"stop:{name}")

        def _broken_start() -> None:
            calls.append("start:mcp_hub")
            raise RuntimeError("boom mcp")

        self.pm.register_lifecycle(
            "ayugram",
            start=lambda: _ok_start("ayugram"),
            stop=lambda: _ok_stop("ayugram"),
        )
        self.pm.register_lifecycle(
            "tg_calls",
            start=lambda: _ok_start("tg_calls"),
            stop=lambda: _ok_stop("tg_calls"),
        )
        self.pm.register_lifecycle("mcp_hub", start=_broken_start, stop=lambda: _ok_stop("mcp_hub"))

        boot = self.pm.start_enabled_plugins()
        self.assertIn("ayugram", boot["started"])
        self.assertIn("tg_calls", boot["started"])
        self.assertIn("mcp_hub", boot["failed"])
        self.assertIn("boom mcp", boot["failed"]["mcp_hub"])
        # Dependency starts before dependent
        self.assertLess(calls.index("start:ayugram"), calls.index("start:tg_calls"))

        statuses = {item["id"]: item for item in list_plugins_status()}
        self.assertEqual(statuses["mcp_hub"]["status"], "error")
        self.assertEqual(statuses["ayugram"]["status"], "active")

        calls.clear()
        set_plugin_enabled("ayugram", False)
        # Dependent stops before dependency
        self.assertEqual(calls, ["stop:tg_calls", "stop:ayugram"])

        calls.clear()
        set_plugin_enabled("tg_calls", True)
        self.assertEqual(calls, ["start:ayugram", "start:tg_calls"])

        calls.clear()
        self.pm.stop_all_plugins(timeout=0.8)
        self.assertIn("stop:ayugram", calls)
        self.assertIn("stop:tg_calls", calls)

    def test_profiles_light_and_international_en(self) -> None:
        res_light = apply_plugin_profile("light")
        self.assertTrue(res_light["ok"])
        self.assertEqual(detect_active_profile(), "light")
        for pid in ("browser_bridge", "spicetify"):
            self.assertTrue(is_plugin_enabled(pid))
        for pid in ("ayugram", "tg_calls", "mcp_hub", "clipboard_guard", "local_recall"):
            self.assertFalse(is_plugin_enabled(pid))

        res_intl = apply_plugin_profile("international_en")
        self.assertTrue(res_intl["ok"])
        self.assertEqual(detect_active_profile(), "international_en")
        self.assertFalse(is_plugin_enabled("ayugram"))
        self.assertFalse(is_plugin_enabled("tg_calls"))
        self.assertFalse(is_plugin_enabled("phone_bot"))
        self.assertFalse(is_plugin_enabled("site_recipes"))
        self.assertTrue(is_plugin_enabled("google_workspace"))
        self.assertTrue(is_plugin_enabled("mcp_hub"))

        set_plugin_enabled("phone_bot", True)
        self.assertEqual(detect_active_profile(), "custom")

    def test_tools_facade_gating_and_active_tools_list(self) -> None:
        self.assertEqual(len(tools_facade.get_active_facade_tools()), 7)

        for pid in (
            "browser_bridge",
            "macro_recorder",
            "desktop_scenes",
            "local_recall",
            "mcp_hub",
            "google_workspace",
            "imap_mail",
            "site_recipes",
            "ayugram",
            "cron_subagents",
            "phone_bot",
            "clipboard_guard",
        ):
            set_plugin_enabled(pid, False)

        active_names = [fn.__name__ for fn in tools_facade.get_active_facade_tools()]
        self.assertNotIn("ayugram", active_names)
        self.assertEqual(len(active_names), 6)

        self.assertEqual(tools_facade.system("scene_save", command="work")["status"], "disabled")
        self.assertEqual(tools_facade.system("mcp_list")["status"], "disabled")
        self.assertEqual(tools_facade.system("cron_list")["status"], "disabled")
        self.assertEqual(tools_facade.system("delegate_task", command="x")["status"], "disabled")
        self.assertEqual(tools_facade.system("phone", command="send_text", content="hi")["status"], "disabled")
        self.assertEqual(tools_facade.system("clipper_guard", command="status")["status"], "disabled")
        self.assertEqual(tools_facade.memory("recall_search", query="ozon")["status"], "disabled")
        self.assertEqual(tools_facade.presets("record_start", name="demo")["status"], "disabled")
        self.assertEqual(tools_facade.google_mail("gmail_read")["status"], "disabled")
        self.assertEqual(tools_facade.google_mail("imap_read")["status"], "disabled")
        self.assertEqual(tools_facade.browser("play_site_media", url="https://example.com")["status"], "disabled")
        self.assertEqual(tools_facade.browser("list_tabs")["status"], "disabled")
        self.assertEqual(tools_facade.ayugram("unread")["status"], "disabled")

        set_plugin_enabled("ayugram", True)
        set_plugin_enabled("tg_calls", False)
        self.assertEqual(tools_facade.ayugram("call_mission", contact="Alex", text="hi")["plugin_id"], "tg_calls")

        with patch("friday.core.tools_facade.silent_web_search", return_value={"status": "ok", "results": []}):
            # Core web_search works even when browser_bridge is off
            res_ws = tools_facade.browser("web_search", query="python")
            self.assertEqual(res_ws.get("status"), "ok")

    def test_prompt_filtering_ru_and_en(self) -> None:
        self.assertEqual(filter_system_prompt_for_plugins(SYSTEM_PROMPT, is_en=False), SYSTEM_PROMPT)
        self.assertEqual(filter_system_prompt_for_plugins(SYSTEM_PROMPT_EN, is_en=True), SYSTEM_PROMPT_EN)

        set_plugin_enabled("ayugram", False)
        set_plugin_enabled("desktop_scenes", False)
        set_plugin_enabled("cron_subagents", False)

        ru_filtered = filter_system_prompt_for_plugins(SYSTEM_PROMPT, is_en=False)
        self.assertNotIn("3. AyuGram", ru_filtered)
        self.assertNotIn("scene_save", ru_filtered)
        self.assertNotIn("delegate_task", ru_filtered)
        self.assertIn("ОТКЛЮЧЁННЫЕ МОДУЛИ", ru_filtered)

        en_filtered = filter_system_prompt_for_plugins(SYSTEM_PROMPT_EN, is_en=True)
        self.assertNotIn("3. AyuGram", en_filtered)
        self.assertNotIn("scene_save", en_filtered)
        self.assertNotIn("delegate_task", en_filtered)
        self.assertIn("DISABLED MODULES", en_filtered)

    def test_fast_router_gates_disabled_modules(self) -> None:
        set_plugin_enabled("macro_recorder", False)
        set_plugin_enabled("desktop_scenes", False)
        set_plugin_enabled("ayugram", False)

        reply_mr = fast_router.try_fast_route("запиши действия тест")
        self.assertIsNotNone(reply_mr)
        self.assertIn("Запись действий", reply_mr)

        reply_sc = fast_router.try_fast_route("сохрани сцену работа")
        self.assertIsNotNone(reply_sc)
        self.assertIn("Сцены рабочего стола", reply_sc)

        reply_ag = fast_router.try_fast_route("что нового в телеге")
        self.assertIsNotNone(reply_ag)
        self.assertIn("AyuGram", reply_ag)

    def test_panel_api_routes(self) -> None:
        got = dispatch_get(None, "/api/plugins", {})
        self.assertIsNotNone(got)
        self.assertTrue(got["ok"])
        self.assertEqual(len(got["plugins"]), 15)
        self.assertEqual(got["active_profile"], "full")

        toggled = dispatch_post(None, "/api/plugins/toggle", {"plugin_id": "mcp_hub", "enabled": False})
        self.assertIsNotNone(toggled)
        self.assertTrue(toggled["ok"])
        self.assertFalse(is_plugin_enabled("mcp_hub"))

        profiled = dispatch_post(None, "/api/plugins/profile", {"profile": "light"})
        self.assertIsNotNone(profiled)
        self.assertTrue(profiled["ok"])
        self.assertEqual(profiled["active_profile"], "light")
        self.assertFalse(is_plugin_enabled("ayugram"))

        err_msg = disabled_plugin_error("mcp_hub", lang="en")
        self.assertEqual(err_msg["status"], "disabled")
        self.assertIn("Modules", err_msg["error"])


if __name__ == "__main__":
    unittest.main()
