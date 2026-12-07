"""Unit & eval tests for Step 3 upgrades: smart 429 cooldowns, Recall dedup, Record & Replay polish, and slang NLU."""

from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from friday.core import fast_router as fr
from friday.core import macro_recorder as mr
from friday.core import recall as recall_mod
from friday.core.agent import FridayAgent
from friday.core.agent_llm import generate_with_fallback, parse_retry_after_seconds
from friday.core.plugin_manager import reset_plugin_manager_for_tests


class SmartCooldownTests(unittest.TestCase):
    def test_parse_retry_after_seconds(self) -> None:
        self.assertEqual(parse_retry_after_seconds(RuntimeError("403 API_KEY_INVALID")), 3600.0)
        self.assertEqual(parse_retry_after_seconds(RuntimeError("429 Quota exceeded; retry in 42s")), 44.0)
        self.assertEqual(parse_retry_after_seconds(RuntimeError('429 {"retryDelay": "35s"}')), 37.0)
        self.assertEqual(parse_retry_after_seconds(RuntimeError("429 Quota exceeded per day (RPD)")), 1800.0)
        self.assertEqual(parse_retry_after_seconds(RuntimeError("429 RESOURCE_EXHAUSTED")), 65.0)

    def test_cooldown_persistence_across_turns_and_auto_expiry(self) -> None:
        ag = FridayAgent.__new__(FridayAgent)
        ag.model = "gemini-m1"
        ag.last_used_model = "gemini-m1"
        ag._api_keys = ["k1", "k2"]
        ag._active_key_idx = 0
        ag._api_key = "k1"
        ag._exhausted_by_key = {0: set(), 1: set()}
        ag._exhausted_models = ag._exhausted_by_key[0]
        ag._model_cooldowns = {}
        ag._dead_models = set()
        ag._slow_models = {}
        ag._discussion_mode = False
        ag._voice_api_key = ""
        ag._voice_client = None
        ag._create_client = lambda _k: SimpleNamespace(models=SimpleNamespace(generate_content=lambda **_kw: (_ for _ in ()).throw(RuntimeError("429 RESOURCE_EXHAUSTED retry in 30s"))))  # type: ignore[assignment]
        ag._client = ag._create_client("k1")

        # When all keys/models fail on 429, cooldowns MUST persist (not clear immediately)
        with patch("friday.core.agent.FALLBACK_MODELS", ["gemini-m1"]):
            with self.assertRaises(RuntimeError):
                generate_with_fallback(ag, config=MagicMock(), contents="ping")

        self.assertIn((0, "gemini-m1"), ag._model_cooldowns)
        self.assertIn((1, "gemini-m1"), ag._model_cooldowns)
        self.assertIn("gemini-m1", ag._exhausted_by_key[0])
        self.assertIn("gemini-m1", ag._exhausted_by_key[1])
        self.assertTrue(ag._is_model_on_cooldown(0, "gemini-m1"))

        # Expired TTL auto-recovers on next prune without restart
        ag._model_cooldowns[(0, "gemini-m1")] = time.monotonic() - 1.0
        self.assertFalse(ag._is_model_on_cooldown(0, "gemini-m1"))
        self.assertNotIn("gemini-m1", ag._exhausted_by_key[0])
        self.assertTrue(ag._is_model_on_cooldown(1, "gemini-m1"))


class RecallOptimizationTests(unittest.TestCase):
    def test_url_canonicalization_dedup_and_wal_mode(self) -> None:
        u1 = "https://www.ozon.ru/product/torsher-145/?oos_search=false&sh=__FZs-6X-g"
        u2 = "https://www.ozon.ru/product/torsher-145/?oos_search=false&sh=__FZs-aL0g#reviews"
        self.assertEqual(recall_mod.canonicalize_recall_url(u1), recall_mod.canonicalize_recall_url(u2))
        self.assertEqual(recall_mod.canonicalize_recall_url(u1), "https://www.ozon.ru/product/torsher-145")

        yt1 = "https://www.youtube.com/watch?v=dQw4w9WgXcQ&utm_source=share"
        yt2 = "https://www.youtube.com/watch?v=dQw4w9WgXcQ&fbclid=xyz"
        self.assertEqual(recall_mod.canonicalize_recall_url(yt1), "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        self.assertEqual(recall_mod.canonicalize_recall_url(yt1), recall_mod.canonicalize_recall_url(yt2))

        self.assertGreaterEqual(recall_mod._DEDUP_WINDOW_SEC, 600.0)

        with tempfile.TemporaryDirectory() as td:
            db_p = Path(td) / "recall.db"
            t0 = 1796000000.0
            id1 = recall_mod.record_recall_event("browser", "brave.exe", "Торшер Ozon", url=u1, ts=t0, db_path=db_p)
            id2 = recall_mod.record_recall_event("browser", "brave.exe", "Торшер Ozon", url=u2, ts=t0 + 250.0, db_path=db_p)
            self.assertEqual(id1, id2)

            con = sqlite3.connect(str(db_p))
            try:
                cnt = con.execute("SELECT COUNT(*) FROM recall_events").fetchone()[0]
                mode = con.execute("PRAGMA journal_mode").fetchone()[0]
            finally:
                con.close()
            self.assertEqual(cnt, 1)
            self.assertEqual(str(mode).lower(), "wal")

    def test_watcher_poll_interval_and_fast_skip(self) -> None:
        w = recall_mod.RecallWatcher()
        self.assertEqual(w.poll_sec, 6.0)
        w._last_hwnd = 101
        w._last_title = "VS Code - test.py"
        w._last_proc = "code.exe"

        with (
            patch.object(recall_mod, "is_recall_enabled", return_value=True),
            patch.object(recall_mod.win32gui, "GetForegroundWindow", return_value=101),
            patch.object(recall_mod.win32gui, "GetWindowText", return_value="VS Code - test.py"),
            patch.object(recall_mod.psutil, "Process") as m_proc,
        ):
            w._last_prune_ts = time.monotonic()
            w._tick()
        m_proc.assert_not_called()


class MacroRecorderPolishTests(unittest.TestCase):
    def test_filters_internal_panel_urls_and_builds_summary_triggers(self) -> None:
        raw = [
            {"action": "open_url", "target": "http://127.0.0.1:18766/#live", "ts": 1.0},
            {"action": "open_url", "target": "brave://settings", "ts": 1.2},
            {"action": "open_url", "target": "https://github.com/openai/repo", "ts": 2.0},
            {"action": "click_ui", "target": "Pull requests", "app": "brave", "ts": 3.0},
        ]
        cleaned = mr.clean_steps_locally(raw)
        self.assertEqual(len(cleaned), 2)
        self.assertEqual(cleaned[0]["target"], "https://github.com/openai/repo")

        preview = mr.format_steps_summary_ru(cleaned)
        self.assertIn("github.com", preview)
        self.assertIn("Pull requests", preview)

        with (
            patch.object(mr, "get_groq_api_key", return_value=""),
            patch.object(mr, "is_openai_compat_configured", return_value=False),
            patch.object(mr, "get_api_key", return_value=""),
        ):
            res = mr.clean_recorded_steps(raw, name_hint="утро", use_llm=True)
        self.assertEqual(res["triggers"], ["утро", "запусти утро", "включи утро"])

        with (
            patch.object(mr, "save_user_routine", return_value={"status": "saved"}),
            patch.object(mr, "get_groq_api_key", return_value=""),
            patch.object(mr, "is_openai_compat_configured", return_value=False),
            patch.object(mr, "get_api_key", return_value=""),
        ):
            mr.start_macro_recording(name="почта", source="unit")
            rec = mr.get_macro_recorder()
            rec.record_step({"action": "open_url", "target": "https://github.com/openai/repo"})
            stop_res = mr.stop_macro_recording(use_llm=True, source="unit")
        self.assertTrue(stop_res["ok"])
        self.assertIn("steps_preview", stop_res)
        self.assertIn("github.com", stop_res["steps_preview"])
        self.assertIn("github.com", stop_res["message"])


class SlangNLUEvalTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        reset_plugin_manager_for_tests(Path(self._tmp.name) / "plugins_state.json")

    def tearDown(self) -> None:
        reset_plugin_manager_for_tests(None)
        self._tmp.cleanup()

    def test_slang_utterances_route_deterministically(self) -> None:
        cases: list[tuple[str, str]] = [
            ("поставь таймер на 5 минут пицца", "dev_ports_timers"),
            ("напомни мне минут через 10 выключить духовку", "dev_ports_timers"),
            ("напомни через полчаса позвонить маме", "dev_ports_timers"),
            ("отмени выключение компьютера", "core_cancel_power"),
            ("сохрани рабочий стол работа", "guard_spatial_scenes"),
            ("сохрани текущую сцену рабочего стола как вечер", "guard_spatial_scenes"),
            ("запомни текущую раскладку окон под именем тест_сцена", "guard_spatial_scenes"),
            ("восстанови сцену работа", "guard_spatial_scenes"),
            ("список сцен", "guard_spatial_scenes"),
            ("удали сцену работа", "guard_spatial_scenes"),
            ("запиши мои действия под названием утро", "wave3_features"),
            ("покажи мышкой как сделать", "wave3_features"),
            ("стоп запись утро", "wave3_features"),
            ("отмени запись", "wave3_features"),
            ("что на порту 18766", "dev_ports_timers"),
            ("сделай чекпоинт тест", "dev_checkpoints_undo"),
            ("какие чекпоинты", "dev_checkpoints_undo"),
            ("отмени последнее действие", "dev_checkpoints_undo"),
            ("история отката", "dev_checkpoints_undo"),
            ("защита от клиппера", "guard_spatial_scenes"),
            ("какая загрузка процессора", "hardware_phone"),
            ("громкость на 40%", "core_volume_media_windows"),
            ("сделай браузер потише на 20%", "core_briefing_music"),
            ("сколько сейчас времени", "core_time_math"),
            ("позвони мне в телеге", "hardware_phone"),
            ("статус автоответчика", "ayugram_away"),
            ("спасибо", "core_dismiss_presets"),
        ]

        patches = [
            patch.object(fr, "set_reminder", return_value={"status": "ok", "id": "t1", "fires_at": "19:00:00"}),
            patch.object(fr, "cancel_shutdown", return_value={"status": "ok", "canceled_action": "shutdown"}),
            patch.object(fr, "save_desktop_scene", return_value={"ok": True, "message": "Сцена сохранена."}),
            patch.object(fr, "restore_desktop_scene", return_value={"ok": True, "message": "Сцена восстановлена."}),
            patch.object(fr, "list_desktop_scenes", return_value=[{"name": "работа"}]),
            patch.object(fr, "delete_desktop_scene", return_value={"ok": True, "name": "работа"}),
            patch.object(fr, "start_macro_recording", return_value={"ok": True}),
            patch.object(fr, "stop_macro_recording", return_value={"ok": True, "name": "утро", "clean_count": 2}),
            patch.object(fr, "cancel_macro_recording", return_value={"ok": True}),
            patch.object(fr, "inspect_port", return_value={"processes": []}),
            patch.object(
                fr,
                "create_checkpoint",
                return_value={"status": "ok", "mode": "zip", "project": "тест", "zip_file": "cp.zip"},
            ),
            patch.object(fr, "list_checkpoints", return_value={"status": "ok", "checkpoints": []}),
            patch.object(fr, "undo_last_action", return_value={"status": "ok", "message": "Отменила."}),
            patch.object(fr, "list_undo_history", return_value={"status": "ok", "items": []}),
            patch.object(fr, "get_clipboard_guard_status", return_value={"enabled": True, "blocked_count": 0}),
            patch.object(fr, "get_pc_status", return_value={"cpu_percent": 14, "ram_used_gb": 8, "ram_total_gb": 16}),
            patch.object(fr, "set_master_volume", return_value=True),
            patch.object(fr, "adjust_app_volume", return_value={"status": "ok", "volume_percent": 80}),
            patch.object(fr, "tg_call_owner", return_value={"ok": True}),
            patch.object(fr, "is_ayugram_away_mode", return_value=False),
            patch.object(fr, "peek_away_report", return_value=[]),
        ]
        with ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            for phrase, expected_route in cases:
                reply, matched_route = fr.trace_fast_route_query(phrase)
                self.assertIsNotNone(reply, f"Expected fast reply for {phrase!r}")
                self.assertEqual(
                    matched_route,
                    expected_route,
                    f"Route mismatch for {phrase!r}: got={matched_route!r} ({reply!r}), expected={expected_route!r}",
                )


if __name__ == "__main__":
    unittest.main()
