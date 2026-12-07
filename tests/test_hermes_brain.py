"""Tests for Hermes-inspired Skills (SKILL.md), Cron Scheduler, FTS5 Session Archive & Context Compressor."""

from __future__ import annotations

import json
import tempfile
import unittest
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from unittest.mock import patch


class HermesBrainTest(unittest.TestCase):
    def test_skills_save_list_load_delete_and_progressive_prompt(self) -> None:
        from friday.core import skills as sk

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertEqual(sk.format_skills_catalog_for_prompt(skills_dir=root), "")

            saved = sk.save_skill(
                name="Запись в барбершоп",
                description="Пошаговый рецепт онлайн-записи через сайт",
                instructions="1. Открой сайт.\n2. Нажми Записаться.\n3. Заполни профиль.",
                triggers="барбершоп, стрижка",
                skills_dir=root,
            )
            self.assertEqual(saved["status"], "saved")
            slug = saved["slug"]
            self.assertTrue((root / slug / "SKILL.md").is_file())

            items = sk.list_skills(skills_dir=root)
            self.assertEqual(len(items), 1)
            self.assertNotIn("body", items[0])
            self.assertEqual(items[0]["slug"], slug)

            loaded_exact = sk.load_skill(slug, skills_dir=root)
            self.assertEqual(loaded_exact["status"], "ok")
            self.assertIn("Нажми Записаться", loaded_exact["body"])

            loaded_query = sk.load_skill("стрижка", skills_dir=root)
            self.assertEqual(loaded_query["status"], "ok")
            self.assertEqual(loaded_query["slug"], slug)

            catalog = sk.format_skills_catalog_for_prompt(skills_dir=root)
            self.assertIn(slug, catalog)
            self.assertIn("skill_load", catalog)
            self.assertNotIn("Нажми Записаться", catalog)

            deleted = sk.delete_skill(slug, skills_dir=root)
            self.assertEqual(deleted["status"], "deleted")
            self.assertEqual(sk.list_skills(skills_dir=root), [])

    def test_cron_matching_russian_parsing_and_scheduler_tick(self) -> None:
        from friday.core import scheduler as sch

        self.assertTrue(sch.cron_matches("30 8 * * *", datetime(2026, 12, 2, 8, 30)))
        self.assertFalse(sch.cron_matches("30 8 * * *", datetime(2026, 12, 2, 8, 31)))
        # 2026-12-04 is Friday (cron dow=5)
        self.assertTrue(sch.cron_matches("0 18 * * 5", datetime(2026, 12, 4, 18, 0)))
        self.assertFalse(sch.cron_matches("0 18 * * 5", datetime(2026, 12, 3, 18, 0)))
        self.assertTrue(sch.cron_matches("*/15 * * * *", datetime(2026, 12, 2, 10, 45)))

        ref_now = datetime(2026, 12, 2, 10, 0)
        self.assertEqual(sch.parse_schedule_spec("каждое утро в 8:30", now=ref_now)["cron"], "30 8 * * *")
        self.assertEqual(sch.parse_schedule_spec("по будням в 9:00", now=ref_now)["cron"], "0 9 * * 1-5")
        self.assertEqual(sch.parse_schedule_spec("каждую пятницу в 18:00", now=ref_now)["cron"], "0 18 * * 5")
        self.assertEqual(sch.parse_schedule_spec("каждые 30 минут", now=ref_now)["every_minutes"], 30)
        once_p = sch.parse_schedule_spec("через 20 минут", now=ref_now)
        self.assertEqual(once_p["kind"], "once")
        self.assertEqual(once_p["once_at"], "2026-12-02T10:20")

        with tempfile.TemporaryDirectory() as td:
            cron_file = Path(td) / "cron_jobs.json"
            c1 = sch.create_cron_job(
                name="Утренняя сводка",
                schedule="каждое утро в 8:30",
                prompt="Проверь погоду",
                mode="agent",
                deliver="island,telegram",
                path=cron_file,
                now=ref_now,
            )
            self.assertEqual(c1["status"], "created")
            c2 = sch.create_cron_job(
                name="Напоминание",
                schedule="через 20 минут",
                prompt="Позвонить",
                mode="notify",
                deliver="island",
                path=cron_file,
                now=ref_now,
            )
            self.assertEqual(c2["status"], "created")

            delivered: list[tuple[str, str]] = []
            runner = sch.CronScheduler()
            runner.configure(
                agent_runner=lambda p: f"Ответ на: {p}",
                on_deliver=lambda job, txt: delivered.append((job["id"], txt)),
            )

            # 10:20 on Dec 2 fires only the one-shot notify job and auto-disables it
            ran_once = runner.check_and_run_due_jobs(now=datetime(2026, 12, 2, 10, 20), path=cron_file)
            self.assertEqual(ran_once, [c2["job"]["id"]])
            jobs_now = sch.list_cron_jobs(path=cron_file)
            once_job = next(j for j in jobs_now if j["id"] == c2["job"]["id"])
            self.assertFalse(once_job["enabled"])
            self.assertEqual(once_job["run_count"], 1)

            # 08:30 on Dec 3 fires only morning cron job once, and won't double-fire at same minute
            ran1 = runner.check_and_run_due_jobs(now=datetime(2026, 12, 3, 8, 30), path=cron_file)
            self.assertEqual(ran1, [c1["job"]["id"]])
            ran_dup = runner.check_and_run_due_jobs(now=datetime(2026, 12, 3, 8, 30), path=cron_file)
            self.assertEqual(ran_dup, [])
            self.assertEqual(delivered[-1][1], "Ответ на: Проверь погоду")

            sch.toggle_cron_job(c1["job"]["id"], enabled=False, path=cron_file)
            self.assertFalse(next(j for j in sch.list_cron_jobs(path=cron_file) if j["id"] == c1["job"]["id"])["enabled"])
            del_res = sch.delete_cron_job(c1["job"]["id"], path=cron_file)
            self.assertEqual(del_res["status"], "deleted")

    def test_session_archive_fts5_search_and_middle_out_compressor(self) -> None:
        from google.genai import types
        from friday.core import session_archive as sa

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "test_memory.db"
            tid1 = sa.archive_turn(
                "Запиши меня в барбершоп Джек Риппер",
                "Записала на завтра в 18:00 к мастеру Алексею.",
                source="chat",
                tools_used=["browser"],
                db_path=db,
            )
            tid2 = sa.archive_turn(
                "Открой Cyberpunk 2077",
                "Запустила Cyberpunk 2077 в Steam.",
                source="voice",
                tools_used=["desktop_ui"],
                db_path=db,
            )
            self.assertGreater(tid1, 0)
            self.assertGreater(tid2, tid1)

            hits = sa.search_sessions("Риппер", db_path=db)
            self.assertEqual(len(hits), 1)
            self.assertIn("барбершоп", hits[0]["user_text"])

            hits_sub = sa.search_sessions("барбер", db_path=db)
            self.assertEqual(len(hits_sub), 1)
            self.assertEqual(sa.get_session_archive_stats(db_path=db)["total_turns"], 2)

        # Build long tool-calling history and verify Middle-Out compression never orphans function_response
        filler = "Очень длинный ответ о результатах сканирования страницы и списка мастеров " * 12
        hist: list[types.Content] = [
            types.Content(role="user", parts=[types.Part.from_text(text="Привет Пятница")]),
            types.Content(role="model", parts=[types.Part.from_text(text="Привет, готова помочь.")]),
        ]
        for idx in range(6):
            hist.extend(
                [
                    types.Content(role="user", parts=[types.Part.from_text(text=f"Шаг {idx}: проверь раздел {idx}. {filler}")]),
                    types.Content(role="model", parts=[types.Part.from_function_call(name="browser", args={"action": "scan_page", "query": str(idx)})]),
                    types.Content(role="user", parts=[types.Part.from_function_response(name="browser", response={"status": "ok", "note": filler})]),
                    types.Content(role="model", parts=[types.Part.from_text(text=f"Готово на шаге {idx}. {filler}")]),
                ]
            )
        hist.extend(
            [
                types.Content(role="user", parts=[types.Part.from_text(text="Финальный вопрос: что в итоге?")]),
                types.Content(role="model", parts=[types.Part.from_text(text="Итог: всё готово.")]),
            ]
        )

        compressed, digest = sa.compress_history_window(hist, max_chars=1500, keep_head=2, keep_tail=6)
        self.assertTrue(digest)
        self.assertLess(len(compressed), len(hist))
        self.assertEqual(compressed[0].parts[0].text, "Привет Пятница")
        self.assertEqual(compressed[-1].parts[0].text, "Итог: всё готово.")
        # Every function_response in compressed must be immediately preceded by a model function_call
        for i, item in enumerate(compressed):
            has_fr = any(getattr(p, "function_response", None) for p in (item.parts or []))
            if has_fr:
                self.assertGreater(i, 0)
                prev_fc = any(getattr(p, "function_call", None) for p in (compressed[i - 1].parts or []))
                self.assertTrue(prev_fc, f"Orphaned function_response at index {i}")

    def test_tools_facade_memory_and_system_hermes_actions(self) -> None:
        from friday.core import scheduler as sch
        from friday.core import session_archive as sa
        from friday.core import skills as sk
        from friday.core import tools_facade as tf

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sk_dir = root / "skills"
            cron_file = root / "cron.json"
            db_file = root / "mem.db"

            with (
                patch.object(sk, "SKILLS_DIR", sk_dir),
                patch.object(sch, "SCHEDULER_PATH", cron_file),
                patch.object(sa, "ARCHIVE_DB_PATH", db_file),
            ):
                sa.archive_turn("Где мы заказывали пиццу?", "В Додо Пицца на Ленина.", db_path=db_file)
                s_save = tf.memory(
                    action="skill_save",
                    key="Заказ пиццы",
                    fact=json.dumps(
                        {"description": "Быстрый заказ в Додо", "instructions": "1. Открой сайт", "triggers": "пицца"},
                        ensure_ascii=False,
                    ),
                )
                self.assertEqual(s_save["status"], "saved")
                self.assertEqual(tf.memory(action="skill_list")["count"], 1)
                self.assertEqual(tf.memory(action="skill_load", key="Заказ пиццы")["status"], "ok")
                sess_res = tf.memory(action="session_search", query="Додо")
                self.assertEqual(sess_res["count"], 1)
                self.assertEqual(tf.memory(action="skill_delete", key="Заказ пиццы")["status"], "deleted")

                c_add = tf.system(
                    action="cron_add",
                    command="каждое утро в 9:00",
                    path="Погода",
                    content="Проверь погоду",
                )
                self.assertEqual(c_add["status"], "created")
                self.assertEqual(tf.system(action="cron_list")["count"], 1)
                c_del = tf.system(action="cron_delete", command=c_add["job"]["id"])
                self.assertEqual(c_del["status"], "deleted")

    def test_web_panel_skills_cron_and_sessions_routes(self) -> None:
        from friday.core import scheduler as sch
        from friday.core import session_archive as sa
        from friday.core import skills as sk
        from friday.ui.web_panel import WebControlPanel

        root_static = Path(__file__).resolve().parent.parent / "friday" / "ui" / "static"
        html = (root_static / "panel.html").read_text(encoding="utf-8")
        mem_js = (root_static / "js" / "memory.js").read_text(encoding="utf-8")
        self.assertIn('id="cardSkills"', html)
        self.assertIn('id="cardCronJobs"', html)
        self.assertIn("export async function saveSkill", mem_js)
        self.assertIn("export async function addCronJob", mem_js)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sk_dir = root / "skills"
            cron_file = root / "cron.json"
            db_file = root / "mem.db"

            panel = WebControlPanel(port=0)
            panel.start()
            port = panel._server.server_address[1]
            base = f"http://127.0.0.1:{port}"
            try:
                with (
                    patch.object(sk, "SKILLS_DIR", sk_dir),
                    patch.object(sch, "SCHEDULER_PATH", cron_file),
                    patch.object(sa, "ARCHIVE_DB_PATH", db_file),
                ):
                    sa.archive_turn("Настрой крон", "Готово, настроила.", db_path=db_file)

                    def _post(ep: str, payload: dict) -> dict:
                        req = urllib.request.Request(
                            f"{base}{ep}",
                            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        with urllib.request.urlopen(req, timeout=5) as r:
                            return json.loads(r.read().decode("utf-8"))

                    sk_resp = _post("/api/skills/save", {"name": "Тест навык", "instructions": "Шаг 1"})
                    self.assertTrue(sk_resp["ok"])
                    cr_resp = _post("/api/cron/add", {"name": "Тест крон", "schedule": "каждые 15 минут", "prompt": "Пинг"})
                    self.assertTrue(cr_resp["ok"])
                    jid = cr_resp["job"]["id"]

                    with urllib.request.urlopen(f"{base}/api/state", timeout=5) as r:
                        st = json.loads(r.read().decode("utf-8"))
                        self.assertEqual(len(st["skills"]), 1)
                        self.assertEqual(len(st["cron_jobs"]), 1)

                    q_enc = urllib.parse.quote("крон")
                    with urllib.request.urlopen(f"{base}/api/sessions/search?q={q_enc}", timeout=5) as r:
                        sr = json.loads(r.read().decode("utf-8"))
                        self.assertEqual(sr["count"], 1)

                    self.assertTrue(_post("/api/cron/toggle", {"id": jid})["ok"])
                    self.assertTrue(_post("/api/cron/delete", {"id": jid})["ok"])
                    self.assertTrue(_post("/api/skills/delete", {"slug": sk_resp["slug"]})["ok"])
            finally:
                panel.stop()

    def test_som_capture_and_click_mark_wrappers(self) -> None:
        import base64
        from friday.core import tools_facade as tf
        from friday.tools import web_forms as wf

        fake_jpeg_b64 = base64.b64encode(b"\xff\xd8\xfffake-jpeg").decode("ascii")
        ext_calls: list[tuple[str, dict]] = []

        def fake_ext(cmd: str, params=None):
            ext_calls.append((cmd, params or {}))
            if cmd == "capture_tab":
                return {
                    "status": "ok",
                    "tab_id": 15,
                    "title": "2GIS",
                    "url": "https://2gis.ru/",
                    "image_b64": fake_jpeg_b64,
                    "marks_count": 2,
                    "marks_text": '[1] a "Джек Риппер"\n[14] button "Записаться"',
                }
            if cmd == "click_mark":
                return {"status": "ok", "mark_id": params["mark_id"], "clicked_text": "Записаться"}
            return {"status": "ok"}

        with (
            patch.object(wf, "_call_ext", side_effect=fake_ext),
            patch.object(wf, "browser_scan_page", return_value={"url": "https://2gis.ru/", "title": "2GIS", "elements_text": "[0:1] button \"Записаться\"", "total_elements": 1}),
        ):
            shot = wf.browser_screenshot_tab()
            self.assertEqual(shot["marks_count"], 2)
            self.assertIn('[14] button "Записаться"', shot["som_marks"])
            self.assertIn("click_mark", shot["som_hint"])
            self.assertEqual(ext_calls[0], ("capture_tab", {"annotate_som": True}))

            res_mark = tf.browser(action="click_mark", element_ref="[14]")
            self.assertEqual(res_mark["status"], "ok")
            self.assertEqual(res_mark["mark_id"], 14)
            self.assertEqual(ext_calls[1], ("click_mark", {"mark_id": 14}))

    def test_subagents_concurrency_queue_recursion_guard_and_cancel(self) -> None:
        import os
        import threading
        import friday.config as cfg_mod
        from friday.core import subagents as sa

        with patch.object(cfg_mod, "load_config", return_value=None):
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("FRIDAY_MAX_SUBAGENTS", None)
                self.assertEqual(cfg_mod.get_max_subagents(), 1)
                with patch.object(cfg_mod, "_upsert_env_var") as m_up:
                    self.assertEqual(cfg_mod.save_max_subagents(99), 6)
                    m_up.assert_called_with("FRIDAY_MAX_SUBAGENTS", "6")
                    self.assertEqual(cfg_mod.save_max_subagents(0), 1)
                    m_up.assert_called_with("FRIDAY_MAX_SUBAGENTS", "1")

        # 1. Free-Tier limit=1 runs 1st worker and queues 2nd, blocks recursion inside worker, then drains 2nd
        mgr = sa.SubagentManager()
        first_started = threading.Event()
        release_first = threading.Event()
        second_started = threading.Event()
        all_done = threading.Event()
        delivered: list[str] = []
        nested_err: list[dict] = []

        def worker1(_task, _offset):
            def _run(goal: str) -> str:
                if goal == "task-1":
                    first_started.set()
                    nested_err.append(mgr.spawn("nested", title="nested"))
                    release_first.wait(timeout=4.0)
                    return "done-1"
                second_started.set()
                return "done-2"
            return _run

        def on_deliv(t):
            delivered.append(t["id"])
            if len(delivered) >= 2:
                all_done.set()

        mgr.configure(worker_factory=worker1, on_deliver=on_deliv)
        with patch.object(sa, "get_max_subagents", return_value=1):
            r1 = mgr.spawn("task-1", title="Первый")
            self.assertEqual(r1["status"], "running")
            self.assertTrue(first_started.wait(timeout=3.0))

            r2 = mgr.spawn("task-2", title="Второй")
            self.assertEqual(r2["status"], "queued")
            self.assertEqual(r2["queue_position"], 1)
            self.assertFalse(second_started.is_set())

            r3 = mgr.spawn("task-3", title="Третий")
            self.assertEqual(r3["status"], "queued")
            canc = mgr.cancel(r3["task_id"])
            self.assertEqual(canc["status"], "cancelled")

            release_first.set()
            self.assertTrue(all_done.wait(timeout=4.0))

        self.assertEqual(len(nested_err), 1)
        self.assertEqual(nested_err[0]["status"], "error")
        self.assertEqual(len(delivered), 2)

        # 2. Paid/Multi-key limit=3 runs 2 workers truly in parallel with distinct key_offset
        mgr_par = sa.SubagentManager()
        barrier = threading.Barrier(2, timeout=3.0)
        seen_offsets: list[int] = []

        def worker_par(_task, offset):
            seen_offsets.append(offset)
            def _run(goal: str) -> str:
                barrier.wait()
                return f"ok:{goal}:{offset}"
            return _run

        mgr_par.configure(worker_factory=worker_par)
        with patch.object(sa, "get_max_subagents", return_value=3):
            p1 = mgr_par.spawn("g1")
            p2 = mgr_par.spawn("g2")
            self.assertEqual(p1["status"], "running")
            self.assertEqual(p2["status"], "running")
            # Wait briefly for both barrier threads to finish
            for _ in range(40):
                if all(mgr_par.get_task(tid)["status"] == "done" for tid in (p1["task_id"], p2["task_id"])):
                    break
                threading.Event().wait(0.05)
        self.assertEqual(sorted(seen_offsets), [0, 1])

    def test_web_panel_subagents_slider_and_routes(self) -> None:
        from friday.ui.panel_routes import state_settings as ss_mod
        from friday.ui.web_panel import WebControlPanel

        root_static = Path(__file__).resolve().parent.parent / "friday" / "ui" / "static"
        html = (root_static / "panel.html").read_text(encoding="utf-8")
        brain_js = (root_static / "js" / "brain.js").read_text(encoding="utf-8")
        self.assertIn('id="max_subagents"', html)
        self.assertIn('id="cardSubagents"', html)
        self.assertIn("_syncSubagentSliderHint", brain_js)

        panel = WebControlPanel(port=0)
        panel.start()
        port = panel._server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        saved_vals: list[int] = [1]
        try:
            with (
                patch.object(ss_mod, "save_max_subagents", side_effect=lambda v: saved_vals.__setitem__(0, int(v)) or int(v)),
                patch.object(ss_mod, "get_max_subagents", side_effect=lambda: saved_vals[0]),
                patch.object(ss_mod, "save_model_name", side_effect=lambda m: m),
                patch.object(ss_mod, "save_proxy_url", return_value=""),
                patch.object(ss_mod, "save_max_steps", return_value=35),
                patch.object(ss_mod, "save_tts_enabled", return_value=True),
                patch.object(ss_mod, "save_wake_word_enabled", return_value=True),
                patch.object(ss_mod, "save_audio_mode", return_value="speakers"),
                patch.object(ss_mod, "save_dialog_window_sec", return_value=0),
                patch.object(ss_mod, "save_tts_voice", return_value="ru-RU-SvetlanaNeural"),
                patch.object(ss_mod, "save_mic_device", return_value=None),
            ):
                req = urllib.request.Request(
                    f"{base}/api/settings",
                    data=json.dumps({"max_subagents": 4}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    self.assertTrue(json.loads(r.read().decode("utf-8"))["ok"])
                self.assertEqual(saved_vals[0], 4)

                with urllib.request.urlopen(f"{base}/api/state", timeout=5) as r:
                    st = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(st["max_subagents"], 4)
                    self.assertIn("subagents", st)

            with urllib.request.urlopen(f"{base}/api/subagents", timeout=5) as r:
                sb = json.loads(r.read().decode("utf-8"))
                self.assertTrue(sb["ok"])
                self.assertIsInstance(sb["tasks"], list)
        finally:
            panel.stop()


if __name__ == "__main__":
    unittest.main()
