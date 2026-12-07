"""Unit tests covering bugs caught during the live E2E audit."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from friday.core import fast_router, tools_facade
from friday.core.agent_llm import is_pure_knowledge_or_chat_query
from friday.core.text_utils import _TurnTruthTracker
from friday.tools import site_watch_progress, web_forms


class TestE2EAuditFixes(unittest.TestCase):
    def test_system_call_owner_dispatches_to_tg_call_owner(self) -> None:
        with (
            mock.patch.object(tools_facade, "is_plugin_enabled", return_value=True),
            mock.patch.object(tools_facade, "tg_call_owner", return_value={"ok": True, "chat_id": 123}) as m_call,
        ):
            res = tools_facade.system(action="call_owner", content="Проект готов!")
        self.assertTrue(res.get("ok"))
        m_call.assert_called_once_with(opening_text="Проект готов!")

    def test_turn_truth_catches_memory_hallucination_and_not_found(self) -> None:
        t1 = _TurnTruthTracker("Закинь себе в голову что тестовый код доступа у нас 7742")
        verdict1, msg1 = t1.evaluate_reply("Всё, записала себе на подкорку этот код — 7742.")
        self.assertEqual(verdict1, "nudge")
        self.assertIn("memory", msg1)

        t1.record("memory", {"action": "remember", "key": "код", "fact": "7742"}, {"status": "saved"})
        verdict2, _ = t1.evaluate_reply("Записала.")
        self.assertEqual(verdict2, "ok")

        # Question about remembering should NOT trigger wants_memory_write
        t_q = _TurnTruthTracker("Ты умеешь запоминать коды?")
        self.assertFalse(t_q.wants_memory_write)

        # memory(forget) returning not_found must block false "Забыла." reply
        t2 = _TurnTruthTracker("Забудь про тестовый код доступа 7742")
        t2.record("memory", {"action": "forget", "key": "тестовый код доступа"}, {"status": "not_found"})
        verdict3, _ = t2.evaluate_reply("Забыла. Больше никакого 7742.")
        self.assertEqual(verdict3, "nudge")

    def test_media_app_volume_delta_and_negative_steps(self) -> None:
        with mock.patch.object(
            tools_facade, "adjust_app_volume", return_value={"status": "ok", "volume_percent": 70}
        ) as m_adj:
            r1 = tools_facade.media(action="app_volume_delta", query="brave", steps=-30)
            r2 = tools_facade.media(action="app_volume", query="brave", steps=-30)
        self.assertEqual(r1.get("volume_percent"), 70)
        self.assertEqual(r2.get("volume_percent"), 70)
        self.assertEqual(m_adj.call_count, 2)

    def test_watch_progress_cleans_latin_c_title_dedupes_url_and_picks_newest(self) -> None:
        self.assertEqual(
            site_watch_progress._clean_media_title("Во все тяжкие (Cериал, 2008) смотреть онлайн в 4К UHD качестве!"),
            "Во все тяжкие",
        )
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "wp.json"
            site_watch_progress.save_watch_progress_store(
                {
                    "_last": "во все тяжкие",
                    "items": {
                        "во все тяжкие": {
                            "title": "Во все тяжкие",
                            "url": "https://v17.fanfilm4k.media/3313-vo-vse-tjazhkie-2008.html",
                            "season": 1,
                            "episode": 1,
                            "current_time": 0.0,
                            "duration": 0.0,
                            "saved_at": 1000,
                        },
                        "во все тяжкие (cериал, 2008)": {
                            "title": "Во все тяжкие (Cериал, 2008)",
                            "url": "https://v17.fanfilm4k.media/3313-vo-vse-tjazhkie-2008.html",
                            "season": 2,
                            "episode": 3,
                            "current_time": 12.5,
                            "duration": 3400.0,
                            "saved_at": 2000,
                        },
                    },
                },
                store,
            )
            found = site_watch_progress.get_watch_progress("Во все тяжкие", store_path=store)
            self.assertEqual(found.get("season"), 2)
            self.assertEqual(found.get("episode"), 3)

            # Upserting via save_active_watch_progress deduplicates same URL
            with mock.patch(
                "friday.tools.site_recipes.browser_inspect_player",
                return_value={
                    "status": "ok",
                    "url": "https://v17.fanfilm4k.media/3313-vo-vse-tjazhkie-2008.html",
                    "title": "Во все тяжкие (Cериал, 2008) смотреть онлайн в 4К UHD качестве!",
                    "season": 2,
                    "episode": 4,
                    "current_time": 5.0,
                    "duration": 2905.0,
                },
            ):
                saved = site_watch_progress.save_active_watch_progress(store_path=store)
            self.assertEqual(saved.get("season"), 2)
            self.assertEqual(saved.get("episode"), 4)
            raw = json.loads(store.read_text(encoding="utf-8"))
            self.assertEqual(list(raw["items"].keys()), ["во все тяжкие"])

    def test_inspect_forms_ignores_search_inputs_in_missing_profile(self) -> None:
        fake_ext = {
            "tab_id": 1,
            "fields": [
                {"ref": "0:1", "tag": "input", "type": "text", "kind": "text", "label": "Найти", "value": ""},
                {"ref": "0:2", "tag": "input", "type": "tel", "kind": "phone", "label": "Телефон", "value": ""},
            ],
        }
        with (
            mock.patch.object(web_forms, "_call_ext", return_value=fake_ext),
            mock.patch.object(web_forms, "get_autofill_map", return_value={}),
        ):
            res = web_forms.browser_inspect_forms(tab_id=1)
        missing_labels = [m["label"] for m in res.get("missing_from_profile", [])]
        self.assertNotIn("Найти", missing_labels)
        self.assertIn("Телефон", missing_labels)

    def test_memory_slang_not_direct_chat_and_relative_fast_app_volume(self) -> None:
        self.assertFalse(is_pure_knowledge_or_chat_query("Закинь себе в голову что тестовый код доступа у нас 7742"))
        with (
            mock.patch.object(fast_router, "adjust_app_volume", return_value={"status": "ok", "volume_percent": 70}) as m_adj,
            mock.patch.object(fast_router, "set_app_volume") as m_set,
        ):
            reply = fast_router.try_fast_route("Сделай браузер потише на 30 процентов")
        self.assertEqual(reply, "Громкость браузер: 70%.")
        m_adj.assert_called_once_with("браузер", -30)
        m_set.assert_not_called()

    def test_timer_slang_duration_message_and_cancel_by_label(self) -> None:
        from friday.core.fast_helpers import _extract_duration_seconds
        from friday.tools.dev_and_timers import TimerManager

        self.assertEqual(_extract_duration_seconds("минут через 10 выключить духовку"), 600)
        with mock.patch.object(
            fast_router,
            "set_reminder",
            return_value={"status": "ok", "id": "t1", "seconds": 600, "fires_at": "19:00:00"},
        ) as m_rem:
            rep = fast_router.try_fast_route("напомни мне минут через 10 выключить духовку")
        m_rem.assert_called_once_with(seconds=600, message="выключить духовку")
        self.assertIn("выключить духовку", rep or "")

        mgr = TimerManager()
        mgr.set_reminder(seconds=300, message="выключить духовку")
        res_sub = mgr.cancel_timers("духовк")
        self.assertEqual(res_sub["canceled"], 1)
        self.assertEqual(mgr.list_timers()["count"], 0)
        mgr.set_reminder(seconds=300, message="чайник")
        self.assertEqual(mgr.cancel_timers("все")["canceled"], 1)

    def test_slang_scene_save_and_macro_record_fast_routes(self) -> None:
        from friday.core.text_utils import _TurnTruthTracker

        self.assertFalse(_TurnTruthTracker("запомни текущую раскладку окон под именем тест_сцена_2").wants_memory_write)
        with (
            mock.patch.object(fast_router, "is_plugin_enabled", return_value=True),
            mock.patch.object(
                fast_router,
                "save_desktop_scene",
                return_value={"ok": True, "message": "Сцена сохранена."},
            ) as m_sc,
            mock.patch.object(
                fast_router,
                "start_macro_recording",
                return_value={"ok": True},
            ) as m_rec,
        ):
            r1 = fast_router.try_fast_route("сохрани текущую сцену рабочего стола как работа")
            r2 = fast_router.try_fast_route("запомни текущую раскладку окон под именем тест_сцена_2")
            r3 = fast_router.try_fast_route("запиши мои действия под названием тест")
        self.assertIn("Сцена", r1 or "")
        self.assertIn("Сцена", r2 or "")
        self.assertIn("Записываю действия", r3 or "")
        self.assertEqual(m_sc.call_args_list[0].kwargs["name"], "работа")
        self.assertEqual(m_sc.call_args_list[1].kwargs["name"], "тест_сцена_2")
        m_rec.assert_called_once_with(name="тест", source="fast_router")


if __name__ == "__main__":
    unittest.main()
