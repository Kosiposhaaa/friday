"""Tests for Level 2 FastRouteRegistry, FacadeActionRegistry, line guardrails & voice collision safety."""

from __future__ import annotations

from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from friday.core import fast_router as fr
from friday.core import tools_facade as tf
from friday.core.fast_routes import (
    list_fast_routes,
    register_fast_route,
    unregister_fast_route,
)
from friday.core.plugin_manager import reset_plugin_manager_for_tests, set_plugin_enabled
from friday.core.tool_handlers import (
    list_facade_actions,
    register_facade_action,
    unregister_facade_action,
)


class ModularRegistriesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        reset_plugin_manager_for_tests(Path(self._tmp.name) / "plugins_state.json")

    def tearDown(self) -> None:
        unregister_fast_route("_test_custom_route")
        unregister_facade_action("system", "_test_custom_action")
        reset_plugin_manager_for_tests(None)
        self._tmp.cleanup()

    def test_line_count_guardrails_after_decentralization(self) -> None:
        root = Path(__file__).resolve().parent.parent / "friday" / "core"
        fr_lines = len((root / "fast_router.py").read_text(encoding="utf-8").splitlines())
        tf_lines = len((root / "tools_facade.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(fr_lines, 350, f"fast_router.py too large: {fr_lines} lines")
        self.assertLess(tf_lines, 800, f"tools_facade.py too large: {tf_lines} lines")

    def test_fast_route_registry_ordering_and_custom_extension(self) -> None:
        routes = list_fast_routes()
        self.assertGreaterEqual(len(routes), 16)
        priorities = [r["priority"] for r in routes]
        self.assertEqual(priorities, sorted(priorities))

        names = [r["name"] for r in routes]
        self.assertLess(names.index("core_cancel_power"), names.index("core_dismiss_presets"))
        self.assertLess(names.index("ayugram_messaging"), names.index("series_video"))
        self.assertLess(names.index("hardware_phone"), names.index("core_launch_semantic"))

        register_fast_route(
            "_test_custom_route",
            5,
            lambda _fr, low, _step: "custom-ok" if low == "тест плагина роут" else None,
            description="Unit test custom route",
        )
        reply, matched = fr.trace_fast_route_query("Пятница, тест плагина роут")
        self.assertEqual(reply, "custom-ok")
        self.assertEqual(matched, "_test_custom_route")

        self.assertTrue(unregister_fast_route("_test_custom_route"))
        reply_after, matched_after = fr.trace_fast_route_query("Пятница, тест плагина роут")
        self.assertIsNone(reply_after)
        self.assertIsNone(matched_after)

    def test_voice_route_no_collision_matrix(self) -> None:
        """Canonical utterances across every domain must hit their exact expected route without hijacking."""
        cases: list[tuple[str, str | None]] = [
            ("сколько сейчас времени", "core_time_math"),
            ("сколько будет два плюс два", "core_time_math"),
            ("отмени выключение пк", "core_cancel_power"),
            ("статус автоответчика", "ayugram_away"),
            ("спасибо", "core_dismiss_presets"),
            ("громкость на 45%", "core_volume_media_windows"),
            ("mute sound", "i18n_dispatch"),
            ("громкость brave на 30%", "core_briefing_music"),
            ("кто писал в телеге", "ayugram_messaging"),
            ("на какой серии я остановился", "series_video"),
            ("сделай чекпоинт тест", "dev_checkpoints_undo"),
            ("отмени последнее действие", "dev_checkpoints_undo"),
            ("защита от клиппера", "guard_spatial_scenes"),
            ("сохрани сцену работа", "guard_spatial_scenes"),
            ("запиши действия тест", "wave3_features"),
            ("что на порту 18766", "dev_ports_timers"),
            ("поставь таймер на 5 минут", "dev_ports_timers"),
            ("где лежит файл readme", "core_file_search"),
            ("позвони мне в телеге", "hardware_phone"),
            ("скинь буфер на телефон", "hardware_phone"),
            ("какая загрузка процессора", "hardware_phone"),
            ("открой папку загрузки", "core_launch_semantic"),
            ("расскажи интересный факт про космос", None),
        ]

        patches = [
            patch.object(fr, "cancel_shutdown", return_value={"status": "ok", "canceled_action": "shutdown"}),
            patch.object(fr, "is_ayugram_away_mode", return_value=False),
            patch.object(fr, "peek_away_report", return_value=[]),
            patch.object(fr, "set_master_volume", return_value=True),
            patch.object(fr, "control_system_media", return_value={"status": "ok", "muted": True}),
            patch.object(fr, "set_app_volume", return_value={"status": "ok"}),
            patch.object(fr, "ayugram_read_unread", return_value={"status": "ok", "unread_chats": []}),
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(fr, "get_watch_progress", return_value={"status": "empty"}),
            patch.object(fr, "create_checkpoint", return_value={"status": "clean", "message": "Чисто."}),
            patch.object(fr, "undo_last_action", return_value={"status": "ok", "message": "Откатила."}),
            patch.object(fr, "get_clipboard_guard_status", return_value={"enabled": True, "blocked_count": 0}),
            patch.object(fr, "save_desktop_scene", return_value={"ok": True, "message": "Сохранила."}),
            patch.object(fr, "start_macro_recording", return_value={"ok": True}),
            patch.object(fr, "inspect_port", return_value={"processes": []}),
            patch.object(fr, "set_reminder", return_value={"fires_at": "12:05"}),
            patch.object(fr, "search_files", return_value={"matches": []}),
            patch.object(fr, "tg_call_owner", return_value={"ok": True}),
            patch.object(fr, "send_clipboard_to_phone", return_value={"status": "ok"}),
            patch.object(fr, "get_pc_status", return_value={"cpu_percent": 12, "ram_total_gb": 16, "ram_used_gb": 8}),
            patch.object(fr, "fs_open", return_value={"status": "ok"}),
        ]
        with ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            for phrase, expected_route in cases:
                reply, matched_route = fr.trace_fast_route_query(phrase)
                self.assertEqual(
                    matched_route,
                    expected_route,
                    f"Collision/mismatch for '{phrase}': got route={matched_route!r} (reply={reply!r}), expected={expected_route!r}",
                )
                if expected_route is None:
                    self.assertIsNone(reply)
                else:
                    self.assertIsNotNone(reply)

    def test_facade_action_registry_coverage_and_custom_action(self) -> None:
        all_actions = list_facade_actions()
        for fac in ("browser", "desktop_ui", "media", "system", "memory", "presets", "google_mail", "ayugram"):
            self.assertIn(fac, all_actions)
            self.assertGreater(len(all_actions[fac]), 0)

        # Custom action can be registered and automatically gated on a plugin without editing tools_facade.py
        register_facade_action(
            "system",
            "_test_custom_action",
            lambda _tf, **kw: {"status": "ok", "echo": kw.get("command", "")},
            plugin_id="mcp_hub",
        )
        ok_res = tf.system(action="_test_custom_action", command="hello")
        self.assertEqual(ok_res, {"status": "ok", "echo": "hello"})

        set_plugin_enabled("mcp_hub", False)
        gated_res = tf.system(action="_test_custom_action", command="hello")
        self.assertEqual(gated_res["status"], "disabled")
        self.assertEqual(gated_res["plugin_id"], "mcp_hub")

        self.assertTrue(unregister_facade_action("system", "_test_custom_action"))
        unknown_res = tf.system(action="_test_custom_action")
        self.assertIn("error", unknown_res)
        self.assertNotEqual(unknown_res.get("status"), "disabled")

    def test_fast_router_and_tools_facade_keep_heavy_deps_lazy(self) -> None:
        import subprocess
        import sys

        probe = (
            "import sys; "
            "from friday.core import fast_router, tools_facade; "
            "heavy = [m for m in ('telethon', 'pytgcalls', 'google.genai', 'uiautomation', 'googleapiclient') if m in sys.modules]; "
            "assert not heavy, f'Eagerly imported heavy deps: {heavy}'; "
            "assert callable(fast_router.tg_call_owner); "
            "assert callable(tools_facade.mcp_list_tools)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(Path(__file__).resolve().parent.parent),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")

    def test_agent_keeps_heavy_integration_deps_lazy(self) -> None:
        import subprocess
        import sys

        probe = (
            "import sys; "
            "from friday.core import agent; "
            "heavy = [m for m in ('telethon', 'pytgcalls', 'sherpa_onnx') if m in sys.modules]; "
            "assert not heavy, f'agent imported heavy deps eagerly: {heavy}'; "
            "assert callable(agent.ayugram_status)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(Path(__file__).resolve().parent.parent),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")

    def test_google_auth_status_allow_network_false_never_calls_load_credentials(self) -> None:
        import friday.tools.google_workspace as gw

        with tempfile.TemporaryDirectory() as tmpdir:
            cred = Path(tmpdir) / "credentials.json"
            tok = Path(tmpdir) / "token.json"
            cred.write_text("{}", encoding="utf-8")
            tok.write_text(json.dumps({"refresh_token": "1//fake-token"}), encoding="utf-8")

            with (
                patch.object(gw, "CREDENTIALS_PATH", cred),
                patch.object(gw, "TOKEN_PATH", tok),
                patch.object(gw, "_load_credentials", side_effect=AssertionError("network refresh must be skipped")),
            ):
                st = gw.google_auth_status(allow_network=False)

        self.assertEqual(st.get("status"), "ok")
        self.assertTrue(st.get("authenticated"))


if __name__ == "__main__":
    unittest.main()
