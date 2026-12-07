"""Unit tests for Wave 3 Item 11: Record & Replay ('Покажи мышкой — я запомню')."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from friday.core.event_bus import (
    TOPIC_MACRO_RECORD_START,
    TOPIC_MACRO_RECORD_STEP,
    TOPIC_MACRO_RECORD_STOP,
    Event,
    get_event_bus,
    subscribe,
)
import friday.core.fast_router as fr
import friday.core.macro_recorder as mr
import friday.core.routines as rt
import friday.core.tools_facade as tf
import friday.ui.panel_routes.chat_workspace as cw


class RecordAndReplayTest(unittest.TestCase):
    def setUp(self) -> None:
        get_event_bus().clear()
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._tmp_routines = Path(self._tmp_dir.name) / "routines.json"
        self._routines_patch = patch.object(rt, "ROUTINES_FILE", self._tmp_routines)
        self._routines_patch.start()
        self._poller_patch = patch.object(mr.MacroRecorderService, "_start_poller_thread", return_value=None)
        self._poller_patch.start()
        mr.cancel_macro_recording(source="test_setup")

    def tearDown(self) -> None:
        mr.cancel_macro_recording(source="test_teardown")
        self._poller_patch.stop()
        self._routines_patch.stop()
        self._tmp_dir.cleanup()
        get_event_bus().clear()

    def test_detect_modifier_hotkey_ignores_plain_typing_and_own_hotkeys(self) -> None:
        # Plain letter or Shift+letter must never be logged
        self.assertIsNone(mr.detect_modifier_hotkey({0x41}, {0x41}))
        self.assertIsNone(mr.detect_modifier_hotkey({0x10, 0x41}, {0x41}))

        # Ctrl+Shift+S captured cleanly
        self.assertEqual(
            mr.detect_modifier_hotkey({0x11, 0x10, 0x53}, {0x53}),
            "ctrl+shift+s",
        )
        # Alt+Tab captured cleanly
        self.assertEqual(
            mr.detect_modifier_hotkey({0x12, 0x09}, {0x09}),
            "alt+tab",
        )
        # Friday's own hotkeys ignored
        self.assertIsNone(mr.detect_modifier_hotkey({0x12, 0x56}, {0x56}))  # alt+v
        self.assertIsNone(mr.detect_modifier_hotkey({0x12, 0x74}, {0x74}))  # alt+f5

    def test_clean_steps_locally_prunes_noise_and_coordinates(self) -> None:
        raw = [
            {"action": "open_app", "target": "explorer", "ts": 10.0},
            {"action": "open_app", "target": "brave", "ts": 10.3},  # transient explorer (<0.85s) dropped
            {"action": "open_url", "target": "https://github.com/my/repo", "ts": 11.2},  # drops redundant brave open_app
            {"action": "open_url", "target": "chrome://settings", "ts": 11.5},  # internal chrome:// ignored
            {"action": "click_ui", "target": "Taskbar", "app": "explorer", "ts": 12.0},  # ignored UI noise
            {"action": "click_ui", "target": "Pull requests", "app": "brave", "x": 412, "y": 195, "ts": 13.0},
            {"action": "click_ui", "target": "Pull requests", "app": "brave", "x": 415, "y": 196, "ts": 13.2},  # dup
            {"action": "hotkey", "target": "ctrl+l", "ts": 14.0},
            {"action": "hotkey", "target": "alt+v", "ts": 14.2},  # own hotkey ignored
        ]
        cleaned = mr.clean_steps_locally(raw)
        self.assertEqual(
            cleaned,
            [
                {"action": "open_url", "target": "https://github.com/my/repo"},
                {"action": "click_ui", "target": "Pull requests", "app": "brave"},
                {"action": "hotkey", "target": "ctrl+l"},
            ],
        )
        for st in cleaned:
            self.assertNotIn("x", st)
            self.assertNotIn("y", st)

    def test_clean_recorded_steps_with_llm_and_safety_guard(self) -> None:
        raw = [
            {"action": "open_app", "target": "code", "ts": 1.0},
            {"action": "click_ui", "target": "Terminal", "app": "code", "ts": 2.0},
            {"action": "hotkey", "target": "ctrl+shift+p", "ts": 3.0},
        ]
        # LLM tries to inject a destructive 'power' step -> safety guard strips it
        llm_json = json.dumps(
            {
                "name": "деплой проекта",
                "triggers": ["деплой проекта", "выкати проект"],
                "reply": "Запускаю деплой!",
                "steps": [
                    {"action": "open_app", "target": "code"},
                    {"action": "click_ui", "target": "Terminal", "app": "code"},
                    {"action": "power", "target": "shutdown"},
                ],
            },
            ensure_ascii=False,
        )
        with (
            patch.object(mr, "get_groq_api_key", return_value="gsk_test"),
            patch.object(mr, "groq_chat_completion", return_value={"ok": True, "content": llm_json}),
        ):
            res = mr.clean_recorded_steps(raw, use_llm=True)
            self.assertTrue(res["ok"])
            self.assertEqual(res["source"], "ai")
            self.assertEqual(res["name"], "деплой проекта")
            self.assertEqual(len(res["steps"]), 2)
            self.assertFalse(any(s["action"] == "power" for s in res["steps"]))

        # Offline fallback when no LLM keys
        with (
            patch.object(mr, "get_groq_api_key", return_value=""),
            patch.object(mr, "is_openai_compat_configured", return_value=False),
            patch.object(mr, "get_api_key", return_value=""),
        ):
            res_loc = mr.clean_recorded_steps(raw, name_hint="мой код", use_llm=True)
            self.assertTrue(res_loc["ok"])
            self.assertEqual(res_loc["source"], "local")
            self.assertEqual(res_loc["name"], "мой код")
            self.assertEqual(len(res_loc["steps"]), 3)

    def test_end_to_end_record_save_and_semantic_replay(self) -> None:
        seen: list[Event] = []
        unsub = subscribe("macro.*", seen.append)
        try:
            st = mr.start_macro_recording(name="проверь почту", source="unit_test")
            self.assertTrue(st["ok"])
            self.assertTrue(st["recording"])
            self.assertEqual(seen[-1].topic, TOPIC_MACRO_RECORD_START)

            rec = mr.get_macro_recorder()
            rec.record_step({"action": "open_app", "target": "brave"})
            rec.record_step({"action": "open_url", "target": "https://mail.google.com"})
            rec.record_step({"action": "click_ui", "target": "Входящие", "app": "brave"})
            self.assertEqual(seen[-1].topic, TOPIC_MACRO_RECORD_STEP)
            self.assertEqual(seen[-1].data["count"], 3)

            with (
                patch.object(mr, "get_groq_api_key", return_value=""),
                patch.object(mr, "is_openai_compat_configured", return_value=False),
                patch.object(mr, "get_api_key", return_value=""),
            ):
                stop_res = mr.stop_macro_recording(save=True, use_llm=True, source="unit_test")

            self.assertTrue(stop_res["ok"])
            self.assertTrue(stop_res["saved"])
            self.assertEqual(stop_res["name"], "проверь почту")
            self.assertEqual(seen[-1].topic, TOPIC_MACRO_RECORD_STOP)

            matched = rt.match_routine_by_intent("проверь почту")
            self.assertEqual(matched, "проверь почту")

            # Replay semantically using mocked browser/app/UIA handlers
            with (
                patch("friday.tools.windows_manager.open_url_in_browser", return_value={"status": "ok"}) as m_url,
                patch("friday.tools.windows_manager.focus_or_open_app", return_value={"status": "focused_existing"}) as m_app,
                patch("friday.tools.ui_inspector.find_ui_target", return_value={"status": "ok", "method": "uia", "element_id": 7}),
                patch("friday.tools.ui_inspector.click_ui_element", return_value={"status": "ok"}) as m_click,
                patch("time.sleep", return_value=None),
            ):
                rep = rt.execute_user_routine("проверь почту")
                self.assertEqual(rep["status"], "ok")
                self.assertEqual(rep["executed"], 2)
                m_url.assert_called_once_with("https://mail.google.com")
                m_app.assert_called_once_with("brave")
                m_click.assert_called_once_with(7)
        finally:
            unsub()

    def test_presets_facade_fast_router_and_rest_api(self) -> None:
        # presets facade
        r1 = tf.presets("record_start", name="вечерний код")
        self.assertTrue(r1["ok"])
        mr.get_macro_recorder().record_step({"action": "open_app", "target": "code"})
        r_st = tf.presets("record_status")
        self.assertTrue(r_st["recording"])
        self.assertEqual(r_st["raw_count"], 1)

        with (
            patch.object(mr, "get_groq_api_key", return_value=""),
            patch.object(mr, "is_openai_compat_configured", return_value=False),
            patch.object(mr, "get_api_key", return_value=""),
        ):
            r_stop = tf.presets("record_stop")
        self.assertTrue(r_stop["saved"])
        r_list = tf.presets("list")
        self.assertIn("вечерний код", r_list["presets"])

        # fast_router RU/EN commands
        rep_start = fr.try_fast_route("Пятница, покажи мышкой")
        self.assertIn("Записываю действия", rep_start)
        mr.get_macro_recorder().record_step({"action": "hotkey", "target": "ctrl+shift+b"})
        with (
            patch.object(mr, "get_groq_api_key", return_value=""),
            patch.object(mr, "is_openai_compat_configured", return_value=False),
            patch.object(mr, "get_api_key", return_value=""),
        ):
            rep_stop = fr.try_fast_route("стоп запись как сборка")
        self.assertIn("сборка", rep_stop)

        # Memory guard: plain 'запомни ...' must NOT trigger macro recorder
        self.assertIsNone(fr.try_fast_route("запомни мой любимый цвет синий"))

        rep_en = fr.try_fast_route("start recording macro deploy")
        self.assertIn("Recording actions", rep_en)
        rep_cancel = fr.try_fast_route("cancel recording")
        self.assertEqual(rep_cancel, "Recording canceled.")

        # REST API
        panel = MagicMock()
        api_start = cw.handle_post(panel, "/api/macro_recorder/start", {"name": "стендап"})
        self.assertTrue(api_start["recording"])
        mr.get_macro_recorder().record_step({"action": "open_url", "target": "https://meet.google.com"})
        api_st = cw.handle_get(panel, "/api/macro_recorder/status", {})
        self.assertTrue(api_st["recording"])
        api_cancel = cw.handle_post(panel, "/api/macro_recorder/cancel", {})
        self.assertTrue(api_cancel["was_recording"])


if __name__ == "__main__":
    unittest.main()
