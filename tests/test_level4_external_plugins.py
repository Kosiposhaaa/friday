"""Level 4 tests: external Plugin SDK, hot-reload, isolation, skills, routes, and presets."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from friday.core import fast_router, tools_facade
from friday.core.agent_prompts import SYSTEM_PROMPT, filter_system_prompt_for_plugins
from friday.core.event_bus import emit
from friday.core.external_plugins import (
    ExternalPluginLoader,
    clear_external_plugins_for_tests,
)
from friday.core.plugin_manager import (
    is_plugin_enabled,
    list_plugins_status,
    reset_plugin_manager_for_tests,
    set_plugin_enabled,
)
from friday.core.skills import list_skills, load_skill
from friday.ui.panel_routes import dispatch_get, dispatch_post


class Level4ExternalPluginTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state_path = self.root / "plugins_state.json"
        self.plugins_dir = self.root / "plugins"
        self.configs_dir = self.root / "plugin_configs"
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        self.configs_dir.mkdir(parents=True, exist_ok=True)
        self.pm = reset_plugin_manager_for_tests(self.state_path)

    def tearDown(self) -> None:
        reset_plugin_manager_for_tests(None)
        self._tmp.cleanup()

    def _write_plugin(
        self,
        pid: str,
        manifest: dict | str,
        code: str = "",
        skill_md: str = "",
    ) -> Path:
        pdir = self.plugins_dir / pid
        pdir.mkdir(parents=True, exist_ok=True)
        if isinstance(manifest, str):
            (pdir / "plugin.json").write_text(manifest, encoding="utf-8")
        else:
            (pdir / "plugin.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        if code:
            (pdir / "main.py").write_text(code, encoding="utf-8")
        if skill_md:
            (pdir / "SKILL.md").write_text(skill_md, encoding="utf-8")
        return pdir

    def test_external_plugin_full_lifecycle_and_clean_teardown(self) -> None:
        self._write_plugin(
            "demo_ext",
            manifest={
                "id": "demo_ext",
                "name_ru": "Демо плагин",
                "name_en": "Demo Plugin",
                "desc_ru": "Тест внешнего SDK",
                "desc_en": "External SDK test",
                "version": "1.2.3",
                "author": "Dev",
                "category": "external",
                "default_enabled": True,
                "prompt_hint": "demo_ext active hint",
                "settings_schema": [
                    {"key": "greeting", "type": "text", "default": "Привет от плагина!"}
                ],
            },
            code="""
from friday.core.event_bus import emit

EVENTS = []
STOPPED = []

def register(api):
    def _route(txt):
        if txt == "тест демо плагин":
            return api.get_config().get("greeting", "ok")
        return None

    api.register_fast_route("hello", 12, _route)
    api.register_action("presets", "ext_demo", lambda who="world", **_kw: {"status": "ok", "who": who})
    api.subscribe("ext.ping", lambda ev: EVENTS.append(ev.data.get("v")))
    api.register_lifecycle(stop=lambda: STOPPED.append(True))
""",
            skill_md="""---
name: "Demo Ext Skill"
description: "Skill bundled inside demo_ext"
triggers: "demo ext"
---

Use `presets(action="ext_demo")` when needed.
""",
        )

        loader = ExternalPluginLoader(self.plugins_dir, self.configs_dir)
        disc = loader.discover_and_load(pm=self.pm)
        self.assertEqual(disc["discovered"], ["demo_ext"])
        self.assertEqual(disc["errors"], {})

        boot = self.pm.start_enabled_plugins()
        self.assertIn("demo_ext", boot["started"])

        # Fast route, facade action, EventBus, SKILL.md, and prompt_hint all work when enabled
        self.assertEqual(fast_router.try_fast_route("пятница, тест демо плагин"), "Привет от плагина!")
        act_res = tools_facade.presets("ext_demo")
        self.assertEqual(act_res.get("status"), "ok")

        emit("ext.ping", {"v": 42}, source="test")
        import friday_ext_plugin_demo_ext as demo_mod  # type: ignore[import-not-found]
        self.assertEqual(demo_mod.EVENTS, [42])

        skill_slugs = [s["slug"] for s in list_skills()]
        self.assertIn("demo_ext", skill_slugs)
        loaded_sk = load_skill("demo_ext")
        self.assertEqual(loaded_sk.get("status"), "ok")

        filtered_prompt = filter_system_prompt_for_plugins(SYSTEM_PROMPT, is_en=False)
        self.assertIn("demo_ext active hint", filtered_prompt)

        # Disabling cleanly unregisters route, action, EventBus handler, skill, prompt hint, and runs stop()
        res_off = set_plugin_enabled("demo_ext", False)
        self.assertTrue(res_off["ok"])
        self.assertFalse(is_plugin_enabled("demo_ext"))
        self.assertEqual(demo_mod.STOPPED, [True])
        self.assertIsNone(fast_router.try_fast_route("пятница, тест демо плагин"))

        act_after = tools_facade.presets("ext_demo")
        self.assertNotEqual(act_after.get("status"), "ok")

        emit("ext.ping", {"v": 99}, source="test")
        self.assertEqual(demo_mod.EVENTS, [42])
        self.assertNotIn("demo_ext", [s["slug"] for s in list_skills()])
        self.assertNotIn("demo_ext active hint", filter_system_prompt_for_plugins(SYSTEM_PROMPT, is_en=False))

        loader.clear_for_tests()

    def test_crash_isolation_and_malformed_manifest(self) -> None:
        self._write_plugin("broken_json", manifest="{not valid json")
        self._write_plugin(
            "crashing_ext",
            manifest={"id": "crashing_ext", "default_enabled": True},
            code='def register(api):\n    raise RuntimeError("boom in register")\n',
        )
        self._write_plugin(
            "healthy_ext",
            manifest={"id": "healthy_ext", "default_enabled": True},
            code='def register(api):\n    api.register_fast_route("ok", 14, lambda t: "healthy" if t == "живой плагин" else None)\n',
        )

        loader = ExternalPluginLoader(self.plugins_dir, self.configs_dir)
        disc = loader.discover_and_load(pm=self.pm)
        self.assertIn("broken_json", disc["errors"])
        self.assertIn("healthy_ext", disc["discovered"])
        self.assertIn("crashing_ext", disc["discovered"])

        boot = self.pm.start_enabled_plugins()
        self.assertIn("healthy_ext", boot["started"])
        self.assertIn("crashing_ext", boot["failed"])
        self.assertIn("boom in register", boot["failed"]["crashing_ext"])

        statuses = {s["id"]: s for s in list_plugins_status()}
        self.assertEqual(statuses["broken_json"]["status"], "error")
        self.assertEqual(statuses["crashing_ext"]["status"], "error")
        self.assertEqual(statuses["healthy_ext"]["status"], "active")
        self.assertEqual(fast_router.try_fast_route("живой плагин"), "healthy")

        loader.clear_for_tests()

    def test_config_persistence_and_panel_routes(self) -> None:
        self._write_plugin(
            "cfg_ext",
            manifest={
                "id": "cfg_ext",
                "default_enabled": True,
                "settings_schema": [
                    {"key": "limit", "type": "number", "default": 10, "min": 1, "max": 99},
                    {"key": "verbose", "type": "bool", "default": False},
                ],
            },
            code="def register(api):\n    pass\n",
        )
        loader = ExternalPluginLoader(self.plugins_dir, self.configs_dir)
        with patch("friday.ui.panel_routes.plugins.get_external_plugin_config", side_effect=loader.get_config), patch(
            "friday.ui.panel_routes.plugins.save_external_plugin_config", side_effect=loader.save_config
        ), patch("friday.ui.panel_routes.plugins.reload_external_plugins", side_effect=loader.reload_all):
            rel = dispatch_post(None, "/api/plugins/reload", {})
            self.assertTrue(rel and rel["ok"])
            self.assertIn("cfg_ext", rel["discovered"])

            got = dispatch_get(None, "/api/plugins/config", {"plugin_id": ["cfg_ext"]})
            self.assertTrue(got and got["ok"])
            self.assertEqual(got["config"]["limit"], 10)
            self.assertFalse(got["config"]["verbose"])

            saved = dispatch_post(
                None,
                "/api/plugins/config",
                {"plugin_id": "cfg_ext", "config": {"limit": "250", "verbose": True}},
            )
            self.assertTrue(saved and saved["ok"])
            # Clamped to schema max=99
            self.assertEqual(saved["config"]["limit"], 99)
            self.assertTrue(saved["config"]["verbose"])

        loader.clear_for_tests()

    def test_external_plugin_fast_route_and_preset_roundtrip_with_teardown(self) -> None:
        self._write_plugin(
            "focus_timer",
            manifest={
                "id": "focus_timer",
                "name_ru": "Фокус-таймер",
                "name_en": "Focus Timer",
                "desc_ru": "Внешний тест-плагин маршрутов и пресетов",
                "desc_en": "External route and preset test plugin",
                "version": "1.0.0",
                "author": "Test",
                "category": "external",
                "default_enabled": False,
            },
            code="""
def register(api):
    state = {"active": False, "minutes": 0}

    def _route(utterance: str):
        low = (utterance or "").lower()
        if "запусти фокус" in low:
            state["active"] = True
            state["minutes"] = 15
            return "Фокус на 15 минут запущен."
        if "статус фокус" in low:
            return f"Фокус активен, осталось {state['minutes']} мин." if state["active"] else "Фокус не запущен."
        if "стоп фокус" in low:
            state["active"] = False
            return "Фокус остановлен."
        return None

    def _status_preset(**_kw):
        return {"status": "ok", "active": state["active"], "minutes": state["minutes"]}

    api.register_fast_route("focus", 35, _route, description="Focus timer route")
    api.register_action("presets", "focus_status", _status_preset)
""",
        )

        clear_external_plugins_for_tests()
        loader = ExternalPluginLoader(self.plugins_dir, self.configs_dir)
        disc = loader.discover_and_load(pm=self.pm)
        self.assertIn("focus_timer", disc["discovered"])
        self.assertEqual(disc["errors"], {})

        # Default disabled in manifest
        self.assertFalse(is_plugin_enabled("focus_timer"))

        # Enable and exercise voice fast-routes & preset status
        res_on = set_plugin_enabled("focus_timer", True)
        self.assertTrue(res_on["ok"])
        self.assertTrue(is_plugin_enabled("focus_timer"))

        start_reply = fast_router.try_fast_route("пятница, запусти фокус")
        self.assertIsNotNone(start_reply)
        self.assertIn("15", start_reply)

        status_reply = fast_router.try_fast_route("статус фокус")
        self.assertIsNotNone(status_reply)
        self.assertIn("осталось", status_reply)

        facade_st = tools_facade.presets("focus_status")
        self.assertEqual(facade_st.get("status"), "ok")
        self.assertTrue(facade_st.get("active"))

        stop_reply = fast_router.try_fast_route("стоп фокус")
        self.assertIsNotNone(stop_reply)
        self.assertIn("остановлен", stop_reply)

        # Clean teardown on disable (external route & preset removed from registries)
        set_plugin_enabled("focus_timer", False)
        self.assertNotIn("ext:focus_timer:focus", [r["name"] for r in fast_router.list_fast_routes()])
        self.assertIsNone(fast_router.try_fast_route("статус фокус"))
        res_after = tools_facade.presets("focus_status")
        self.assertNotEqual(res_after.get("status"), "ok")
        self.assertIn("error", res_after)
        loader.clear_for_tests()


if __name__ == "__main__":
    unittest.main()
