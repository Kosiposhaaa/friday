"""Tests for Confirm Gate, Auto-Skill Learning, OpenAI-Compat LLM, DPAPI Vault, and Outbound Call Mission."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


class JarvisKillerTest(unittest.TestCase):
    def test_confirm_gate_labels_voice_and_island_render(self) -> None:
        from friday.core import confirm_gate as cg
        from friday.core import tools_facade as tf
        from friday.tools import web_forms as wf
        from friday.ui.island import DynamicIsland

        try:
            # 1. Dangerous label classification (RU & EN)
            self.assertTrue(cg.is_dangerous_browser_label("Оплатить 1450 ₽"))
            self.assertTrue(cg.is_dangerous_browser_label("Оформить заказ"))
            self.assertTrue(cg.is_dangerous_browser_label("Подтвердить запись"))
            self.assertTrue(cg.is_dangerous_browser_label("Pay now"))
            self.assertTrue(cg.is_dangerous_browser_label("Checkout"))
            self.assertFalse(cg.is_dangerous_browser_label("Выбрать услугу"))
            self.assertFalse(cg.is_dangerous_browser_label("Следующая серия"))

            # 2. Headless (no UI callback) non-blocking fallback blocks click_text & click_mark
            cg.set_confirm_ui_callbacks(None, None)
            blocked_txt = wf.browser_click_text("Оплатить заказ")
            self.assertEqual(blocked_txt.get("status"), "needs_confirmation")
            self.assertEqual(blocked_txt.get("blocked_by"), "confirm_gate")

            wf._LAST_SOM_LABELS.clear()
            wf._LAST_SOM_LABELS["14"] = "Подтвердить запись"
            blocked_mark = wf.browser_click_mark("14")
            self.assertEqual(blocked_mark.get("status"), "needs_confirmation")

            blocked_bin = tf.system(action="empty_recycle_bin")
            self.assertEqual(blocked_bin.get("status"), "needs_confirmation")

            # 3. Interactive callback approved via voice 'Да, подтверждаю'
            opened: list[dict] = []

            def _on_open(req: dict) -> None:
                opened.append(req)
                threading.Thread(
                    target=lambda: cg.try_resolve_voice_confirmation("Да, подтверждаю"),
                    daemon=True,
                ).start()

            cg.set_confirm_ui_callbacks(on_open=_on_open, on_clear=lambda _rid: None)
            res_ok = cg.request_confirmation("browser_click", "Нажать Оплатить?", timeout_sec=5.0)
            self.assertTrue(res_ok["approved"])
            self.assertEqual(res_ok["status"], "approved")
            self.assertEqual(len(opened), 1)

            # 4. Interactive callback rejected via voice 'нет, отмена'
            def _on_open_reject(_req: dict) -> None:
                threading.Thread(
                    target=lambda: cg.try_resolve_voice_confirmation("нет, отмена"),
                    daemon=True,
                ).start()

            cg.set_confirm_ui_callbacks(on_open=_on_open_reject, on_clear=lambda _rid: None)
            res_no = cg.request_confirmation("browser_click", "Оплатить?", timeout_sec=5.0)
            self.assertFalse(res_no["approved"])
            self.assertEqual(res_no["status"], "rejected")

            # Unrelated utterance returns None when nothing is pending
            self.assertIsNone(cg.try_resolve_voice_confirmation("какая погода"))

            # 5. Dynamic Island renders 'confirm' state with valid [Да]/[Нет] hit rects
            isl = DynamicIsland()
            img = isl.render_frame_image(
                state="confirm",
                lines=["Нажать Оплатить 1450 ₽?"],
                width=340,
                height=68,
                phase=0.5,
            )
            self.assertGreater(img.width, 300)
            self.assertIsNotNone(isl._btn_yes_rect)
            self.assertIsNotNone(isl._btn_no_rect)
            self.assertLess(isl._btn_yes_rect[2], isl._btn_no_rect[0])
        finally:
            cg.set_confirm_ui_callbacks(None, None)

    def test_auto_skill_learning_gating_redaction_and_save(self) -> None:
        from friday.core import skill_learner as sl
        from friday.core import skills as sk

        with tempfile.TemporaryDirectory() as td:
            skills_root = Path(td) / "skills"
            fake_steps = [
                {"tool": "browser", "args": {"action": "open_url", "url": "https://site.ru"}, "result": {"status": "ok"}},
                {"tool": "browser", "args": {"action": "type", "text": "my_login_pass", "password": "secret"}, "result": {"status": "ok"}},
                {"tool": "browser", "args": {"action": "click_mark", "element_ref": "5"}, "result": {"status": "ok"}},
            ]

            sanitized = sl._sanitize_steps_for_skill(fake_steps)
            s_dump = json.dumps(sanitized, ensure_ascii=False)
            self.assertNotIn("secret", s_dump)
            self.assertIn("<SECRET_REDACTED>", s_dump)

            with patch.object(sl, "is_auto_skill_learning_enabled", return_value=True), patch.object(
                sl, "is_inside_subagent", return_value=False
            ):
                # Too few steps (<3) -> False
                self.assertFalse(sl.should_extract_skill("открой сайт записи", fake_steps[:2], "Готово.", existing_skills=[]))
                # Failed reply -> False
                self.assertFalse(sl.should_extract_skill("открой сайт записи", fake_steps, "Ошибка: не удалось.", existing_skills=[]))
                # >=3 successful steps -> True
                self.assertTrue(sl.should_extract_skill("запишись на мойку авто через сайт", fake_steps, "Готово, заполнила.", existing_skills=[]))

                fake_payload = json.dumps(
                    {
                        "should_save": True,
                        "name": "Онлайн запись на мойку",
                        "description": "Пошаговая запись на автомойку через сайт",
                        "triggers": "мойка, автомойка, записаться",
                        "instructions": "1. Открой сайт мойки.\n2. Выбери услугу через click_mark.\n3. Заполни форму.",
                    },
                    ensure_ascii=False,
                )
                fake_agent = SimpleNamespace(
                    _client=SimpleNamespace(
                        models=SimpleNamespace(
                            generate_content=lambda **_kw: SimpleNamespace(text=fake_payload)
                        )
                    ),
                    model="gemini-3.5-flash-lite",
                    _exhausted_models=set(),
                    _dead_models=set(),
                )
                orig_dir = sk.SKILLS_DIR
                try:
                    sk.SKILLS_DIR = skills_root
                    with patch.object(sl, "get_llm_provider", return_value="gemini"):
                        saved = sl.extract_and_save_skill(
                            fake_agent,
                            "запишись на автомойку через сайт",
                            fake_steps,
                            "Готово, заполнила.",
                        )
                finally:
                    sk.SKILLS_DIR = orig_dir

                self.assertIsNotNone(saved)
                assert saved is not None
                self.assertEqual(saved["status"], "saved")
                listed = sk.list_skills(skills_dir=skills_root)
                self.assertEqual(len(listed), 1)
                # Deduplicate when similar triggers already exist
                self.assertFalse(
                    sl.should_extract_skill(
                        "записаться на мойку автомойку",
                        fake_steps,
                        "Готово.",
                        existing_skills=listed,
                    )
                )

    def test_openai_compat_local_proxy_bypass_and_tool_loop(self) -> None:
        from friday import config as cfg
        from friday.core import agent as ag_mod
        from friday.core import openai_compat as oc

        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / ".env"
            saved_env = dict(os.environ)
            try:
                with patch.object(cfg, "ENV_PATH", env_file):
                    cfg.save_llm_provider("openai_compat")
                    cfg.save_openai_compat_preset("ollama")
                    cfg.save_openai_compat_base_url("http://127.0.0.1:11434/v1")
                    cfg.save_openai_compat_model("qwen2.5:14b")
                    cfg.save_openai_compat_api_key("")

                    self.assertEqual(cfg.get_llm_provider(), "openai_compat")
                    self.assertTrue(cfg.is_local_url("http://127.0.0.1:11434/v1"))
                    self.assertTrue(cfg.is_local_url("http://localhost:1234/v1"))
                    self.assertFalse(cfg.is_local_url("https://openrouter.ai/api/v1"))
                    self.assertTrue(cfg.is_openai_compat_configured())

                    # Verify local Ollama client bypasses remote SOCKS5 proxy
                    oc.reset_openai_compat_http_client()
                    seen_client_kwargs: list[dict] = []

                    class _FakeClient:
                        is_closed = False

                        def close(self) -> None:
                            pass

                    def _fake_httpx_client(**kwargs):
                        seen_client_kwargs.append(kwargs)
                        return _FakeClient()

                    with patch.object(oc.httpx2, "Client", side_effect=_fake_httpx_client), patch.object(
                        oc, "get_httpx_client_kwargs", return_value={"proxy": "socks5://127.0.0.1:1080"}
                    ):
                        oc._get_client("http://127.0.0.1:11434/v1")
                        oc._get_client("https://openrouter.ai/api/v1")
                    self.assertNotIn("proxy", seen_client_kwargs[0])
                    self.assertEqual(seen_client_kwargs[1].get("proxy"), "socks5://127.0.0.1:1080")
                    oc.reset_openai_compat_http_client()

                    # Test tool loop via FridayAgent with ZERO Gemini keys
                    agent = ag_mod.FridayAgent(api_key="", persist_history=False)
                    calls_seen: list[dict] = []
                    responses = iter(
                        [
                            {
                                "ok": True,
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "system",
                                            "arguments": json.dumps({"action": "pc_status"}),
                                        },
                                    }
                                ],
                                "model": "qwen2.5:14b",
                            },
                            {
                                "ok": True,
                                "content": "Процессор нагружен слабо, всё в норме.",
                                "tool_calls": [],
                                "model": "qwen2.5:14b",
                            },
                        ]
                    )
                    agent._tool_map["system"] = lambda **kw: calls_seen.append(kw) or {"cpu_percent": 12}
                    with patch.object(oc, "openai_compat_chat_completion", side_effect=lambda *_a, **_k: next(responses)), patch.object(
                        ag_mod, "try_fast_route", return_value=None
                    ):
                        reply = agent.ask("какое состояние процессора на компе")

                    self.assertEqual(len(calls_seen), 1)
                    self.assertEqual(calls_seen[0].get("action"), "pc_status")
                    self.assertIn("Процессор", reply)
                    self.assertEqual(agent.last_used_model, "compat:qwen2.5:14b")
            finally:
                os.environ.clear()
                os.environ.update(saved_env)

    def test_openai_compat_disables_thinking_and_strips_think_tags(self) -> None:
        from types import SimpleNamespace
        from friday.core import openai_compat as oc

        oc.reset_openai_compat_http_client()

        # 1. Ollama + qwen3.5:4b -> reasoning_effort=none + think=False + /no_think + strip <think>
        sent_payloads: list[dict] = []

        class _FakeClientOllama:
            def post(self, _url, headers=None, json=None, timeout=None):
                sent_payloads.append(json)
                return SimpleNamespace(
                    status_code=200,
                    json=lambda: {
                        "model": "qwen3.5:4b",
                        "choices": [{"message": {"content": "<think>40 lines of reasoning\n</think>\nПривет!", "tool_calls": []}}],
                    },
                )

        orig_msgs = [{"role": "system", "content": "Ты Пятница."}, {"role": "user", "content": "Привет"}]
        with patch.object(oc, "_get_client", return_value=_FakeClientOllama()):
            res = oc.openai_compat_chat_completion(
                orig_msgs,
                base_url="http://127.0.0.1:11434/v1",
                api_key="",
                model="qwen3.5:4b",
            )
        self.assertTrue(res["ok"])
        self.assertEqual(res["content"], "Привет!")
        self.assertEqual(orig_msgs[0]["content"], "Ты Пятница.")
        self.assertEqual(sent_payloads[0]["reasoning_effort"], "none")
        self.assertEqual(sent_payloads[0]["think"], False)
        self.assertNotIn("chat_template_kwargs", sent_payloads[0])
        self.assertIn("/no_think", sent_payloads[0]["messages"][0]["content"])

        # 2. LM Studio + qwen/qwen3-4b -> sends extra keys, retries once cleanly on 400, caches fallback
        lms_payloads: list[dict] = []

        class _FakeClientLms:
            def post(self, _url, headers=None, json=None, timeout=None):
                lms_payloads.append(dict(json))
                if len(lms_payloads) == 1:
                    return SimpleNamespace(status_code=400, text="unknown field chat_template_kwargs")
                return SimpleNamespace(
                    status_code=200,
                    json=lambda: {
                        "model": "qwen/qwen3-4b",
                        "choices": [{"message": {"content": "<think>cut off without closing", "tool_calls": []}}],
                    },
                )

        with patch.object(oc, "_get_client", return_value=_FakeClientLms()):
            res2 = oc.openai_compat_chat_completion(
                [{"role": "user", "content": "Два слова"}],
                base_url="http://127.0.0.1:1234/v1",
                api_key="",
                model="qwen/qwen3-4b",
            )
            res3 = oc.openai_compat_chat_completion(
                [{"role": "user", "content": "Три слова"}],
                base_url="http://127.0.0.1:1234/v1",
                api_key="",
                model="qwen/qwen3-4b",
            )
        self.assertTrue(res2["ok"])
        self.assertTrue(res3["ok"])
        self.assertEqual(res2["content"], "")
        self.assertEqual(lms_payloads[0]["reasoning_effort"], "none")
        self.assertEqual(lms_payloads[0]["think"], False)
        self.assertEqual(lms_payloads[0]["chat_template_kwargs"], {"enable_thinking": False})
        for idx in (1, 2):
            self.assertNotIn("reasoning_effort", lms_payloads[idx])
            self.assertNotIn("think", lms_payloads[idx])
            self.assertNotIn("chat_template_kwargs", lms_payloads[idx])
        self.assertEqual(lms_payloads[1]["messages"][0], {"role": "system", "content": "/no_think"})
        oc.reset_openai_compat_http_client()

    def test_dpapi_roundtrip(self) -> None:
        from friday.core import vault as v

        secret_pw = "Super$ecretPass_2026!"
        cipher = v.dpapi_encrypt(secret_pw)
        self.assertIsInstance(cipher, str)
        self.assertNotEqual(cipher, secret_pw)
        self.assertEqual(v.dpapi_decrypt(cipher), secret_pw)

    def test_outbound_call_mission_gate_dialog_summary_and_panel_routes(self) -> None:
        from friday.core import call_chat as cc
        from friday.core import confirm_gate as cg
        from friday.tools import tg_call as tc
        from friday.ui import web_panel as wp_mod

        # 1. Mission gate when confirmed=False & headless
        cg.set_confirm_ui_callbacks(None, None)
        gated = tc.tg_call_contact("@barber_admin", "Узнай свободное время на завтра", confirmed=False)
        self.assertFalse(gated["ok"])
        self.assertEqual(gated["status"], "needs_confirmation")
        self.assertEqual(gated["blocked_by"], "confirm_gate")

        # 2. Mission negotiation turn + [END_CALL] + summary
        ctx = cc.build_call_mission_context(
            contact="Иван",
            mission="Узнай цену стрижки и окно завтра после 18:00",
            owner_name="Алексей",
        )
        self.assertIn("Алексей", ctx["opening_text"])
        with patch.object(cc, "_call_fastest_llm", return_value="Отлично, записала на 18:30, спасибо! [END_CALL]"):
            spoken, hangup = cc.ask_call_mission(None, ctx, "Есть завтра окно на 18:30 за 1500 рублей.")
        self.assertTrue(hangup)
        self.assertNotIn("[END_CALL]", spoken)
        self.assertIn("18:30", spoken)

        with patch.object(cc, "_call_fastest_llm", return_value="Договорились на 18:30 завтра, цена 1500 руб."):
            summary = cc.summarize_call_mission(None, ctx)
        self.assertIn("18:30", summary)

        # 3. HTTP endpoints on WebControlPanel: confirm, tg_call/mission
        panel = wp_mod.WebControlPanel(host="127.0.0.1", port=0)
        panel.start()
        port = panel._server.server_port
        try:
            def _post(path: str, body: dict) -> dict:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}{path}",
                    data=json.dumps(body).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5.0) as r:
                    return json.loads(r.read().decode("utf-8"))

            def _get(path: str) -> dict:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5.0) as r:
                    return json.loads(r.read().decode("utf-8"))

            # Confirm routes
            pend = _get("/api/confirm/pending")
            self.assertTrue(pend["ok"])
            self.assertIsNone(pend["pending"])

            # Mission call HTTP route
            with patch("friday.ui.panel_routes.integrations.tg_call_contact", return_value={"ok": True, "contact": "@barber"}) as m_call:
                mr = _post("/api/tg_call/mission", {"contact": "@barber", "mission": "Запиши на 19:00"})
            self.assertTrue(mr["ok"])
            m_call.assert_called_once()
            self.assertTrue(m_call.call_args.kwargs["confirmed"])
        finally:
            panel.stop()
