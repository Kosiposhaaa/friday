"""Tests for Stage 1: structured user profile, web form agent tools, and profile UI."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class WebFormsAndProfileTest(unittest.TestCase):
    def test_user_profile_store_aliases_phone_and_prompt(self) -> None:
        from friday.core import user_profile

        with tempfile.TemporaryDirectory() as tmp:
            prof_path = Path(tmp) / "user_profile.json"
            with patch.object(user_profile, "USER_PROFILE_PATH", prof_path):
                empty = user_profile.load_user_profile()
                self.assertEqual(empty["full_name"], "")
                self.assertEqual(user_profile.format_user_profile_for_prompt(), "")

                saved = user_profile.save_user_profile(
                    {
                        "full_name": "Алексей Смирнов",
                        "phone": "8 (999) 123-45-67",
                        "city": "Алматы",
                    }
                )
                self.assertEqual(saved["status"], "saved")
                self.assertEqual(saved["profile"]["phone"], "+79991234567")

                upd = user_profile.update_profile_field("почта", "alex@example.com")
                self.assertEqual(upd["field"], "email")
                self.assertEqual(upd["value"], "alex@example.com")

                bad = user_profile.update_profile_field("несуществующее_поле", "x")
                self.assertIn("error", bad)

                af = user_profile.get_autofill_map()
                self.assertEqual(af["first_name"], "Алексей")
                self.assertEqual(af["last_name"], "Смирнов")
                self.assertEqual(af["phone"], "+79991234567")

                prompt_txt = user_profile.format_user_profile_for_prompt()
                self.assertIn("Алексей Смирнов", prompt_txt)
                self.assertIn("+79991234567", prompt_txt)
                self.assertIn("Дата рождения", prompt_txt)

    def test_web_forms_inspect_fill_select_and_whatsapp(self) -> None:
        from friday.core import user_profile
        from friday.tools import web_forms

        with tempfile.TemporaryDirectory() as tmp:
            prof_path = Path(tmp) / "user_profile.json"
            with patch.object(user_profile, "USER_PROFILE_PATH", prof_path):
                user_profile.save_user_profile(
                    {"full_name": "Алексей Смирнов", "phone": "+79991112233"}
                )

                fake_inspect = {
                    "tab_id": 10,
                    "title": "Запись",
                    "url": "https://example.test/book",
                    "total_fields": 2,
                    "fields": [
                        {"ref": "1:1", "kind": "phone", "label": "Телефон", "value": "", "required": True},
                        {"ref": "1:2", "kind": "comment", "label": "Комментарий", "value": "", "required": False},
                    ],
                }
                with patch.object(web_forms._BRIDGE, "call", return_value=fake_inspect):
                    res = web_forms.browser_inspect_forms()
                    self.assertEqual(len(res["ready_from_profile"]), 1)
                    self.assertEqual(res["ready_from_profile"][0]["ref"], "1:1")
                    self.assertEqual(len(res["missing_from_profile"]), 1)
                    self.assertEqual(res["missing_from_profile"][0]["ref"], "1:2")

                captured: dict[str, object] = {}

                def fake_bridge_call(cmd: str, params: dict | None = None):
                    captured["cmd"] = cmd
                    captured["params"] = params or {}
                    return {"status": "ok", "filled": [{"ref": "1:1", "kind": "phone", "value": "+79991112233"}]}

                with patch.object(web_forms._BRIDGE, "call", side_effect=fake_bridge_call):
                    fill_res = web_forms.browser_fill_form(fields_json='{"comment": "фейд"}')
                    self.assertEqual(captured["cmd"], "fill_form")
                    vals = captured["params"]["values"]  # type: ignore[index]
                    self.assertEqual(vals["phone"], "+79991112233")
                    self.assertEqual(vals["comment"], "фейд")
                    self.assertIn("submit_policy", fill_res)

                bad_json = web_forms.browser_fill_form(fields_json="{bad")
                self.assertIn("error", bad_json)

                with patch.object(web_forms._BRIDGE, "call", return_value={"ok": True, "selected": "18:00"}) as sel_mock:
                    sel_res = web_forms.browser_select_option("2:5", "18:00")
                    self.assertTrue(sel_res["ok"])
                    sel_mock.assert_called_once()

    def test_tools_facade_and_profile_ui_integrity(self) -> None:
        from friday.core import tools_facade, user_profile

        with tempfile.TemporaryDirectory() as tmp:
            prof_path = Path(tmp) / "user_profile.json"
            with patch.object(user_profile, "USER_PROFILE_PATH", prof_path):
                res_set = tools_facade.memory("profile_set", key="телефон", fact="+77015554433")
                self.assertEqual(res_set["field"], "phone")
                res_get = tools_facade.memory("profile_get")
                self.assertEqual(res_get["profile"]["phone"], "+77015554433")

        with patch.object(tools_facade, "browser_inspect_forms", return_value={"total_fields": 0}) as m_insp:
            self.assertEqual(tools_facade.browser("inspect_forms")["total_fields"], 0)
            m_insp.assert_called_once()

        root = Path(__file__).resolve().parent.parent / "friday" / "ui" / "static"
        html = (root / "panel.html").read_text(encoding="utf-8")
        profile_js = (root / "js" / "profile.js").read_text(encoding="utf-8")

        self.assertIn('id="cardUserProfile"', html)
        self.assertIn('id="up_phone"', html)
        self.assertIn('onclick="saveUserProfile()"', html)
        self.assertIn("export function applyUserProfileState", profile_js)
        self.assertIn("export async function saveUserProfile", profile_js)

        emoji_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u26FF]")
        self.assertEqual(emoji_re.findall(html), [])
        self.assertEqual(emoji_re.findall(profile_js), [])

        # Verify every relative ES module import in static/js points to an existing file
        js_dir = root / "js"
        for js_file in js_dir.glob("*.js"):
            src = js_file.read_text(encoding="utf-8")
            for imp_rel in re.findall(r"""from\s+['"](\./[^'"]+)['"]""", src):
                target_path = (js_file.parent / imp_rel).resolve()
                self.assertTrue(
                    target_path.is_file(),
                    f"Broken JS module import {imp_rel!r} in {js_file.name}",
                )

    def test_booking_requests_route_to_tools_and_gemini(self) -> None:
        import friday.core.groq_runner as gr_mod
        from friday.core.agent import FridayAgent

        for cmd in (
            "запиши меня на стрижку в ближайшем барбершопе",
            "заполни форму на этом сайте",
            "закажи доставку еды рядом",
            "открой 2гис",
        ):
            self.assertFalse(FridayAgent._is_pure_knowledge_or_chat_query(cmd), cmd)

        ag = FridayAgent()
        ag._last_tool_domain = "browser"
        self.assertIsNone(ag._try_direct_knowledge_answer("давай фейд на 18:00"))

        with (
            patch.object(gr_mod, "get_groq_api_key", return_value="gsk_test"),
            patch.object(gr_mod, "get_llm_provider", return_value="hybrid"),
        ):
            self.assertFalse(
                ag._should_use_groq("запиши меня на стрижку в ближайшем барбершопе")
            )

    def test_episodic_memory_save_search_and_prompt(self) -> None:
        from friday.core import episodes

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "memory.db"
            with patch.object(episodes, "MEMORY_DB_PATH", db_path):
                self.assertEqual(episodes.format_episodes_for_prompt(), "")
                saved = episodes.record_episode(
                    category="барбершоп",
                    place="TopGun",
                    service="Фейд",
                    price="6000",
                    address="ул. Абая 10",
                    contact="@topgun_barber",
                )
                self.assertEqual(saved["status"], "saved")
                found = episodes.search_episodes("topgun")
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0]["service"], "Фейд")
                prompt_block = episodes.format_episodes_for_prompt()
                self.assertIn("TopGun", prompt_block)
                self.assertIn("6000", prompt_block)

    def test_browser_screenshot_tab_returns_jpeg_and_elements(self) -> None:
        import base64
        from friday.tools import web_forms

        sample_b64 = base64.b64encode(b"\xff\xd8\xff\xe0fakejpeg").decode("ascii")
        bridge_reply = {
            "status": "ok",
            "tab_id": 42,
            "title": "2GIS",
            "url": "https://2gis.ru/search/barber",
            "image_b64": sample_b64,
        }
        scan_reply = {"total_elements": 1, "elements_text": '[0:5] a "Записаться"'}
        with (
            patch.object(web_forms._BRIDGE, "call", return_value=bridge_reply),
            patch.object(web_forms, "browser_scan_page", return_value=scan_reply),
        ):
            res = web_forms.browser_screenshot_tab()
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["_image_jpeg"], b"\xff\xd8\xff\xe0fakejpeg")
            self.assertNotIn("image_b64", res)
            self.assertIn("Записаться", res["elements_text"])

    def test_booking_routes_to_smart_tier_and_episode_facade(self) -> None:
        from friday.core import episodes, tools_facade
        from friday.core.agent import FridayAgent

        self.assertEqual(
            FridayAgent._select_route_tier("запиши меня на стрижку в ближайшем барбершопе"),
            "smart",
        )
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "memory.db"
            with patch.object(episodes, "MEMORY_DB_PATH", db_path):
                save_res = tools_facade.memory(
                    "episode_save",
                    key="барбершоп",
                    fact='{"place": "OldBoy", "service": "Стрижка", "price": "5000"}',
                )
                self.assertEqual(save_res["status"], "saved")
                search_res = tools_facade.memory("episode_search", query="oldboy")
                self.assertEqual(search_res["count"], 1)
                self.assertEqual(search_res["episodes"][0]["place"], "OldBoy")

        with patch.object(tools_facade, "browser_screenshot_tab", return_value={"status": "ok"}) as m_shot:
            self.assertEqual(tools_facade.browser("screenshot")["status"], "ok")
            m_shot.assert_called_once()

    def test_truth_tracker_nudges_lazy_booking_refusal(self) -> None:
        from friday.core.text_utils import _TurnTruthTracker

        tracker = _TurnTruthTracker("запиши меня на завтра в ближайший барбершоп")
        verdict, nudge_msg = tracker.evaluate_reply(
            "Саша, у меня нет доступа к твоим картам и сервисам записи."
        )
        self.assertEqual(verdict, "nudge")
        self.assertIn("2gis.ru/search", nudge_msg)

        ok_tracker = _TurnTruthTracker("запиши меня на завтра в ближайший барбершоп")
        verdict_ok, _ = ok_tracker.evaluate_reply("Какую стрижку и на какое время выбираем?")
        self.assertEqual(verdict_ok, "ok")

    def test_browser_click_text_and_click_point_wrappers(self) -> None:
        from friday.core import tools_facade
        from friday.tools import web_forms

        with (
            patch.object(web_forms._BRIDGE, "call", return_value={"status": "ok", "clicked_text": "Джек Риппер"}) as m_call,
            patch.object(web_forms, "browser_scan_page", return_value={"url": "https://2gis.ru/", "title": "2ГИС", "elements_text": "[0:1] button \"Записаться\""}),
        ):
            r_txt = web_forms.browser_click_text("Джек Риппер", wait_after_ms=0)
            self.assertEqual(r_txt["status"], "ok")
            self.assertIn("Записаться", r_txt["elements_text"])
            m_call.assert_called_with("click_text", {"query": "Джек Риппер"})

            r_pt = web_forms.browser_click_point("450,320", wait_after_ms=0)
            self.assertEqual(r_pt["status"], "ok")
            m_call.assert_called_with("click_point", {"x": 450.0, "y": 320.0})

        bad_pt = web_forms.browser_click_point("abc")
        self.assertIn("error", bad_pt)

        with patch.object(tools_facade, "browser_click_text", return_value={"status": "ok"}) as m_ct:
            self.assertEqual(tools_facade.browser("click_text", query="Онлайн-запись")["status"], "ok")
            m_ct.assert_called_once()

    def test_persisted_history_skips_collapsed_screenshots_and_thoughts(self) -> None:
        import json
        from types import SimpleNamespace
        from friday.core.agent import FridayAgent

        with tempfile.TemporaryDirectory() as tmp:
            ag = FridayAgent()
            ag._persist_history = True
            ag._history_path = Path(tmp) / "chat_history.json"
            ag.history = [
                SimpleNamespace(role="user", parts=[SimpleNamespace(text="джек риппер", thought=False)]),
                SimpleNamespace(role="user", parts=[SimpleNamespace(text="[старый скриншот свёрнут]", thought=False)]),
                SimpleNamespace(role="model", parts=[SimpleNamespace(text="thought", thought=True)]),
                SimpleNamespace(role="model", parts=[SimpleNamespace(text="Готово, открыла.", thought=False)]),
            ]
            ag._save_persisted_history()
            saved = json.loads(ag._history_path.read_text(encoding="utf-8"))
            self.assertEqual(
                saved,
                [
                    {"role": "user", "text": "джек риппер"},
                    {"role": "model", "text": "Готово, открыла."},
                ],
            )

    def test_dynamic_persona_name_gender_and_panel_branding(self) -> None:
        from friday.core.persona import (
            build_persona_header,
            build_tts_test_phrase,
            enforce_assistant_gender,
        )
        from friday.ui import web_panel as wp_mod

        male_hdr = build_persona_header(name="Игорь", gender="male", style="main")
        self.assertIn("Ты — Игорь", male_hdr)
        self.assertIn("в мужском роде", male_hdr)

        self.assertEqual(
            enforce_assistant_gender("Я поняла, сделала и открыла 3 серию.", gender="male"),
            "Я понял, сделал и открыл 3 серию.",
        )
        self.assertEqual(
            enforce_assistant_gender("Я понял и сделал.", gender="female"),
            "Я поняла и сделала.",
        )
        self.assertIn("Игорь на связи", build_tts_test_phrase("Игорь", "male"))
        self.assertIn("готов к работе", build_tts_test_phrase("Игорь", "male"))

        with patch.object(wp_mod, "get_assistant_name", return_value="Игорь"):
            ssr = wp_mod._render_panel_html()
            self.assertIn("<title>Игорь</title>", ssr)
            self.assertIn("data-brand-name>Игорь<", ssr)

        root = Path(__file__).resolve().parent.parent / "friday" / "ui" / "static"
        html = (root / "panel.html").read_text(encoding="utf-8")
        brain_js = (root / "js" / "brain.js").read_text(encoding="utf-8")
        self.assertIn('id="assistant_gender"', html)
        self.assertIn("data-brand-name", html)
        self.assertIn("export function applyAssistantBrand", brain_js)

    def test_web_forms_auto_reloads_stale_extension_on_unknown_command(self) -> None:
        from friday.tools import web_forms

        calls: list[str] = []

        def fake_bridge_call(cmd: str, params=None):
            calls.append(cmd)
            if len(calls) == 1:
                return {"error": "Неизвестная команда: click_text"}
            if cmd == "reload_extension":
                return {"status": "reloading"}
            return {"status": "ok", "clicked_text": "Джек Риппер"}

        with (
            patch.object(web_forms._BRIDGE, "call", side_effect=fake_bridge_call),
            patch.object(web_forms.time, "sleep"),
            patch.object(
                web_forms,
                "browser_scan_page",
                return_value={"url": "https://2gis.ru/", "title": "2ГИС", "elements_text": ""},
            ),
        ):
            res = web_forms.browser_click_text("Джек Риппер", wait_after_ms=0)
            self.assertEqual(res["status"], "ok")
            self.assertEqual(calls, ["click_text", "reload_extension", "click_text"])

    def test_desktop_click_coords_blocked_during_browser_turn(self) -> None:
        from types import SimpleNamespace
        from friday.core.agent import FridayAgent

        ag = FridayAgent()
        ag._last_tool_domain = "browser"
        desktop_called: list[dict] = []
        ag._tool_map = {
            "desktop_ui": lambda **kw: desktop_called.append(kw) or {"status": "ok"},
        }

        fc = SimpleNamespace(name="desktop_ui", args={"action": "click_coords", "x": 500, "y": 500})
        resp1 = SimpleNamespace(
            candidates=[SimpleNamespace(content=SimpleNamespace(role="model", parts=[]))],
            function_calls=[fc],
            text="",
        )
        resp2 = SimpleNamespace(
            candidates=[SimpleNamespace(content=SimpleNamespace(role="model", parts=[]))],
            function_calls=[],
            text="Поняла, использую browser.",
        )

        seen_steps: list[dict] = []
        with patch.object(ag, "_generate_with_fallback", side_effect=[resp1, resp2]):
            reply = ag._run_turn_loop(
                on_step=lambda fn, a, r, ms: seen_steps.append(r),
                steps_limit=4,
                user_text="джек риппер",
            )
        self.assertEqual(desktop_called, [])
        self.assertIn("ЗАПРЕЩЕНО", seen_steps[0]["error"])
        self.assertIn("Поняла", reply)

    def test_static_js_serving_busts_submodule_cache(self) -> None:
        import urllib.request
        from friday.ui.web_panel import WebControlPanel

        panel = WebControlPanel(host="127.0.0.1", port=18895)
        panel.start()
        try:
            app_src = urllib.request.urlopen("http://127.0.0.1:18895/static/js/app.js").read().decode("utf-8")
            self.assertIn("./profile.js?v=", app_src)
            self.assertIn("./brain.js?v=", app_src)
            self.assertIn("./live.js?v=", app_src)
            prof_src = urllib.request.urlopen("http://127.0.0.1:18895/static/js/profile.js?v=1").read().decode("utf-8")
            self.assertIn("./api.js?v=", prof_src)
        finally:
            panel.stop()

    def test_extension_modular_imports_and_handlers(self) -> None:
        ext_dir = Path(__file__).resolve().parent.parent / "browser_extension"
        bg_src = (ext_dir / "background.js").read_text(encoding="utf-8")
        self.assertIn('importScripts("dom_scanner.js", "player_agent.js", "form_agent.js", "music_agent.js")', bg_src)

        defined_funcs: set[str] = set()
        for fname in ("background.js", "dom_scanner.js", "player_agent.js", "form_agent.js", "music_agent.js"):
            p = ext_dir / fname
            self.assertTrue(p.is_file(), f"Missing extension module: {fname}")
            src = p.read_text(encoding="utf-8")
            defined_funcs.update(re.findall(r"(?:async\s+)?function\s+(handle[A-Z]\w+)\s*\(", src))

        referenced_handlers = set(re.findall(r"\b(handle[A-Z]\w+)\b", bg_src))
        referenced_handlers.discard("handleCommand")
        self.assertTrue(referenced_handlers, "Expected handler references in background.js")
        missing = sorted(referenced_handlers - defined_funcs)
        self.assertEqual(missing, [], f"Undefined extension handlers: {missing}")

    def test_web_panel_modular_routes_and_404s(self) -> None:
        import json
        import urllib.error
        import urllib.request
        from friday.ui.web_panel import WebControlPanel

        panel = WebControlPanel(port=0)
        panel.start()
        self.assertIsNotNone(panel._server)
        port = panel._server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        try:
            for ep in (
                "/api/state",
                "/api/health",
                "/api/feed",
                "/api/mcp/installed",
                "/api/gigaam/status",
            ):
                with urllib.request.urlopen(f"{base}{ep}", timeout=5) as r:
                    self.assertEqual(r.status, 200, ep)
                    data = json.loads(r.read().decode("utf-8"))
                    self.assertIsInstance(data, dict, ep)

            for missing_ep in ("/legacy", "/api/does_not_exist"):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"{base}{missing_ep}", timeout=5)
                self.assertEqual(ctx.exception.code, 404, missing_ep)
        finally:
            panel.stop()

    def test_music_priority_config_and_provider_detection(self) -> None:
        import friday.config as cfg_mod
        from friday.tools.music_hub import detect_provider_from_text, strip_provider_phrase

        norm = cfg_mod._normalize_music_priority(["yandex_music", "invalid", "spotify", "yandex_music"])
        self.assertEqual(
            norm,
            ["yandex_music", "spotify", "youtube_music", "soundcloud", "vk_music", "apple_music"],
        )

        self.assertEqual(detect_provider_from_text("включи кишлака в яндекс музыке"), "yandex_music")
        self.assertEqual(detect_provider_from_text("поставь трек на youtube music"), "youtube_music")
        self.assertEqual(detect_provider_from_text("включи lofi на саундклауде"), "soundcloud")
        self.assertEqual(detect_provider_from_text("поставь в вк музыке мияги"), "vk_music")
        self.assertEqual(detect_provider_from_text("включи в спотифае моргенштерна"), "spotify")

        self.assertEqual(strip_provider_phrase("кишлак в яндекс музыке"), "кишлак")
        self.assertEqual(strip_provider_phrase("Miyagi на саундклауде"), "Miyagi")

    def test_music_hub_priority_routing_and_smtc_enrichment(self) -> None:
        from friday.core import fast_router as fr
        from friday.tools import music_hub as mh

        fake_smtc = [
            {
                "app_id": "Brave.exe",
                "provider": "browser",
                "app_label": "Браузер",
                "status": "Playing",
                "is_playing": True,
                "artist": "Кишлак",
                "title": "Самый худший день",
                "current": True,
            }
        ]
        fake_tabs = {
            "tabs": [
                {
                    "id": 77,
                    "active": False,
                    "audible": True,
                    "title": "Кишлак — Самый худший день — Яндекс Музыка",
                    "url": "https://music.yandex.ru/album/1/track/2",
                }
            ]
        }
        with (
            patch.object(mh, "is_spicetify_connected", return_value=False),
            patch.object(mh, "list_smtc_sessions", return_value=fake_smtc),
            patch.object(mh, "is_bridge_connected", return_value=True),
            patch.object(mh, "browser_list_tabs", return_value=fake_tabs),
        ):
            np = mh.get_music_now_playing(use_cache=False)
        self.assertTrue(np["is_playing"])
        self.assertEqual(np["provider"], "yandex_music")
        self.assertEqual(np["provider_label"], "Яндекс Музыка")
        self.assertIn("Кишлак", np["display"])

        # Priority order #1 = yandex_music -> calls browser extension music_play
        ext_calls: list[tuple[str, dict]] = []

        def fake_ext(cmd: str, params=None):
            ext_calls.append((cmd, params or {}))
            return {"status": "ok", "clicked": True, "matched": "Кишлак"}

        with (
            patch.object(mh, "get_music_priority", return_value=["yandex_music", "spotify", "youtube_music", "soundcloud", "vk_music"]),
            patch.object(mh, "is_bridge_connected", return_value=True),
            patch.object(mh, "_call_ext", side_effect=fake_ext),
        ):
            res_p1 = mh.play_music("кишлак")
            self.assertEqual(res_p1["provider"], "yandex_music")
            self.assertEqual(ext_calls[0], ("music_play", {"service": "yandex_music", "query": "кишлак"}))

            res_explicit = mh.play_music("lofi на саундклауде")
            self.assertEqual(res_explicit["provider"], "soundcloud")
            self.assertEqual(ext_calls[1], ("music_play", {"service": "soundcloud", "query": "lofi"}))

        # Zero-LLM fast_router track play route works even with Spicetify offline
        with (
            patch.object(fr, "is_spicetify_connected", return_value=False),
            patch.object(fr, "play_music", return_value={"status": "ok", "provider_label": "Яндекс Музыка", "matched": "Кишлак"}) as m_pm,
        ):
            rep = fr.try_fast_route("пятница включи кишлак в яндекс музыке")
        m_pm.assert_called_once_with(query="кишлак", provider="yandex_music")
        self.assertIn("Включила Кишлак", rep)
        self.assertIn("Яндекс Музыка", rep)

    def test_web_panel_music_priority_and_icons_ui(self) -> None:
        import json
        import urllib.request
        import friday.config as cfg_mod
        from friday.tools import music_hub as mh
        from friday.ui.panel_routes import integrations as integ_mod
        from friday.ui.web_panel import WebControlPanel

        root = Path(__file__).resolve().parent.parent / "friday" / "ui" / "static"
        html = (root / "panel.html").read_text(encoding="utf-8")
        apps_js = (root / "js" / "apps.js").read_text(encoding="utf-8")
        self.assertIn('id="musicNowPlayingBox"', html)
        self.assertIn('id="musicPriorityList"', html)
        self.assertIn("export function musicBrandSvg", apps_js)
        self.assertIn("export async function moveMusicPriority", apps_js)

        panel = WebControlPanel(port=0)
        panel.start()
        self.assertIsNotNone(panel._server)
        port = panel._server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        mem_order = ["spotify", "yandex_music", "youtube_music", "soundcloud", "vk_music"]
        try:
            def _fake_save(o):
                mem_order[:] = cfg_mod._normalize_music_priority(o)
                return list(mem_order)

            with (
                patch.object(cfg_mod, "save_music_priority", side_effect=_fake_save),
                patch.object(integ_mod, "save_music_priority", side_effect=_fake_save),
                patch.object(cfg_mod, "get_music_priority", side_effect=lambda: list(mem_order)),
                patch.object(mh, "get_music_priority", side_effect=lambda: list(mem_order)),
                patch.object(mh, "list_smtc_sessions", return_value=[]),
            ):
                req = urllib.request.Request(
                    f"{base}/api/music/priority",
                    data=json.dumps({"priority": ["youtube_music", "yandex_music"]}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    resp = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(resp["ok"])
                    self.assertEqual(resp["music_hub"]["priority"][:2], ["youtube_music", "yandex_music"])

                with urllib.request.urlopen(f"{base}/api/state", timeout=5) as r:
                    st = json.loads(r.read().decode("utf-8"))
                    self.assertIn("music_hub", st)
                    self.assertEqual(st["music_hub"]["providers"][0]["id"], "youtube_music")
        finally:
            panel.stop()

    def test_panel_js_bundle_imports_and_window_handlers(self) -> None:
        from html.parser import HTMLParser
        import json
        import shutil
        import subprocess
        import urllib.request
        from friday.ui import web_panel as wp_mod
        from friday.ui.web_panel import WebControlPanel

        root = Path(__file__).resolve().parent.parent / "friday" / "ui" / "static"
        js_dir = root / "js"
        html_text = (root / "panel.html").read_text(encoding="utf-8")

        # 1. Verify 0 duplicate HTML IDs and balanced tags
        ids = re.findall(r'\bid="([^"]+)"', html_text)
        dups = sorted({x for x in ids if ids.count(x) > 1})
        self.assertEqual(dups, [], f"Duplicate HTML IDs: {dups}")

        void_tags = {
            "area", "base", "br", "col", "embed", "hr", "img",
            "input", "link", "meta", "param", "source", "track", "wbr",
        }

        class _TagBalanceParser(HTMLParser):
            def __init__(self) -> None:
                super().__init__()
                self.stack: list[str] = []
                self.errors: list[str] = []

            def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
                t = tag.lower()
                if t not in void_tags:
                    self.stack.append(t)

            def handle_endtag(self, tag: str) -> None:
                t = tag.lower()
                if t in void_tags:
                    return
                if not self.stack or self.stack[-1] != t:
                    self.errors.append(f"Mismatched </{t}> (stack tail={self.stack[-3:]})")
                    return
                self.stack.pop()

        parser = _TagBalanceParser()
        parser.feed(html_text)
        self.assertEqual(parser.errors, [], f"HTML tag errors: {parser.errors}")
        self.assertEqual(parser.stack, [], f"Unclosed HTML tags: {parser.stack}")

        # 2. Verify every ES import symbol across all static JS files exists in its target module
        exports: dict[str, set[str]] = {}
        for js_file in sorted(js_dir.glob("*.js")):
            src = js_file.read_text(encoding="utf-8")
            sym_set = set(re.findall(r"export\s+(?:async\s+)?(?:function|const|let|var|class)\s+([a-zA-Z_$][\w$]*)", src))
            for block in re.findall(r"export\s*\{([^}]+)\}", src):
                for tok in block.split(","):
                    tok = tok.strip()
                    if " as " in tok:
                        sym_set.add(tok.split(" as ")[-1].strip())
                    elif tok:
                        sym_set.add(tok)
            exports[js_file.name] = sym_set

        for js_file in sorted(js_dir.glob("*.js")):
            src = js_file.read_text(encoding="utf-8")
            for m in re.finditer(r"import\s*\{([^}]+)\}\s*from\s*['\"]\.\/([^'\"]+)['\"]", src):
                target = m.group(2)
                syms = [s.strip().split(" as ")[0].strip() for s in m.group(1).split(",") if s.strip()]
                missing = [s for s in syms if s not in exports.get(target, set())]
                self.assertEqual(missing, [], f"Broken import in {js_file.name} -> {target}: {missing}")

        # 3. Verify every inline event handler function in panel.html is exposed on window in app.js
        app_src = (js_dir / "app.js").read_text(encoding="utf-8")
        m_win = re.search(r"Object\.assign\(\s*window\s*,\s*\{([\s\S]*?)\}\s*\)", app_src)
        self.assertIsNotNone(m_win, "Missing Object.assign(window, ...) block in app.js")
        win_exports = {
            tok.split(":")[0].strip()
            for tok in m_win.group(1).splitlines()
            if tok.strip() and not tok.strip().startswith("//")
        }
        win_exports = {k.rstrip(",") for k in win_exports if k.rstrip(",")}
        js_builtins = {"if", "for", "while", "switch", "catch", "Number", "String", "Boolean", "Date"}
        missing_handlers: set[str] = set()
        for attr_val in re.findall(r'\bon(?:click|change|input|keydown|dblclick|mousedown)="([^"]+)"', html_text):
            for fn_name in re.findall(r"(?<!\.)\b([a-zA-Z_$][\w$]*)\s*\(", attr_val):
                if fn_name not in js_builtins and fn_name not in win_exports:
                    missing_handlers.add(fn_name)
        self.assertEqual(sorted(missing_handlers), [], f"Missing window handlers from panel.html: {sorted(missing_handlers)}")

        # 4. Verify live bundle endpoint, node --check, no-store headers, and /api/client_error
        ssr_html = wp_mod._render_panel_html()
        self.assertIn("/static/js/app.js?bundle=1&v=", ssr_html)

        panel = WebControlPanel(port=0)
        panel.start()
        self.assertIsNotNone(panel._server)
        port = panel._server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        try:
            with urllib.request.urlopen(f"{base}/static/js/app.js?bundle=1", timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertIn("no-store", r.headers.get("Cache-Control", ""))
                bundle_js = r.read().decode("utf-8")
            self.assertIn("window.__FRIDAY_PANEL_READY__ = true", bundle_js)
            if shutil.which("node"):
                chk = subprocess.run(["node", "--check"], input=bundle_js, text=True, encoding="utf-8", capture_output=True, timeout=20)
                self.assertEqual(chk.returncode, 0, f"Bundled JS syntax error: {chk.stderr}")
                boot_harness = (
                    "const stubEl = new Proxy({}, { get: (t, k) => {"
                    " if (k === 'style') return { setProperty(){} };"
                    " if (k === 'dataset') return {};"
                    " if (k === 'classList') return { add(){}, remove(){}, toggle(){}, contains(){ return false; } };"
                    " if (['addEventListener','removeEventListener','setAttribute','removeAttribute','focus','blur','appendChild','scrollIntoView'].includes(k)) return () => {};"
                    " if (k === 'querySelector' || k === 'closest') return () => null;"
                    " if (k === 'querySelectorAll') return () => [];"
                    " if (k === 'getBoundingClientRect') return () => ({left:0,top:0,width:100,height:100});"
                    " return t[k]; }});"
                    "global.window = global; global.addEventListener = () => {}; global.removeEventListener = () => {};"
                    "global.location = { href: 'http://127.0.0.1/', search: '', hash: '', replace(){} };"
                    "global.navigator = { userAgent: 'test', clipboard: { writeText: async()=>{} } };"
                    "global.localStorage = { getItem:()=>null, setItem(){}, removeItem(){} };"
                    "global.sessionStorage = { getItem:()=>null, setItem(){}, removeItem(){} };"
                    "global.document = { documentElement: stubEl, body: stubEl, head: stubEl, visibilityState: 'visible', readyState: 'complete', getElementById: () => stubEl, querySelector: () => stubEl, querySelectorAll: () => [], createElement: () => stubEl, addEventListener: () => {}, removeEventListener: () => {} };"
                    "global.fetch = async () => ({ ok: true, json: async () => ({}), text: async () => '' });"
                    "global.setTimeout = () => 1; global.setInterval = () => 1; global.clearTimeout = () => {}; global.clearInterval = () => {}; global.requestAnimationFrame = () => 1;"
                    "global.CustomEvent = class { constructor(t,o){this.type=t;this.detail=o&&o.detail;} }; global.Event = class { constructor(t){this.type=t;} };"
                    "global.HTMLElement = class {}; global.matchMedia = () => ({ matches: false, addEventListener(){} });\n"
                    + bundle_js
                    + "\nif (!global.__FRIDAY_PANEL_READY__) process.exit(2);\n"
                )
                boot_res = subprocess.run(["node", "-"], input=boot_harness, text=True, encoding="utf-8", capture_output=True, timeout=20)
                self.assertEqual(boot_res.returncode, 0, f"Bundled JS boot crash: {boot_res.stderr}")

            for ep in ("/api/state", "/api/feed?after=0"):
                with urllib.request.urlopen(f"{base}{ep}", timeout=5) as r:
                    self.assertEqual(r.status, 200, ep)
                    self.assertIn("no-store", r.headers.get("Cache-Control", ""), ep)

            req = urllib.request.Request(
                f"{base}/api/client_error",
                data=json.dumps({"kind": "unit_test", "message": "ok", "source": "panel", "line": 1}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                resp = json.loads(r.read().decode("utf-8"))
                self.assertTrue(resp.get("ok"))
        finally:
            panel.stop()

    def test_web_chat_dedup_busy_lock_voice_state_reset_and_default_live_tab(self) -> None:
        import threading
        import time
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from friday.ui.panel_routes.chat_workspace import _handle_chat_send
        from friday.ui.web_panel import WebControlPanel

        calls: list[str] = []
        started = threading.Event()
        release = threading.Event()

        class _SlowAgent:
            is_cancelled = False

            def ask(self, text: str, on_step=None, images=None) -> str:
                calls.append(text)
                started.set()
                release.wait(timeout=2.0)
                return "Готово!"

        voice_stub = SimpleNamespace(_busy=False, _dialog_until=time.monotonic() - 5.0)
        panel = WebControlPanel(agent=_SlowAgent(), voice=voice_stub)
        panel.set_voice_state("thinking", "Думаю...")

        # 1. Expired dialog state auto-resets inside get_feed()
        panel.set_voice_state("dialog", "Слушаю продолжение...")
        feed_expired = panel.get_feed(after=0)
        self.assertEqual(feed_expired["voice_state"]["state"], "idle")

        # 2. _handle_chat_send sets _chat_busy synchronously & blocks concurrent second send
        panel.set_voice_state("thinking", "Думаю...")
        with patch("threading.Thread") as th_cls:
            th_inst = MagicMock()
            th_cls.return_value = th_inst
            res1 = _handle_chat_send(panel, {"text": "Привет"})
            self.assertTrue(res1["ok"])
            self.assertTrue(panel._chat_busy.is_set())
            res2 = _handle_chat_send(panel, {"text": "Второй запрос"})
            self.assertFalse(res2["ok"])
        panel._chat_busy.clear()

        # 3. Rapid identical send within 1.5s is deduped instead of duplicating user messages
        with patch("threading.Thread") as th_cls:
            th_cls.return_value = MagicMock()
            res_dedup = _handle_chat_send(panel, {"text": "Привет"})
            self.assertTrue(res_dedup["ok"])
            self.assertTrue(res_dedup.get("deduped"))
            self.assertFalse(th_cls.called)

        # 4. Real _run_web_command resets stuck thinking voice_state back to idle
        panel._last_web_send = ("", 0, 0.0)
        res_real = _handle_chat_send(panel, {"text": "Реальный тест"})
        self.assertTrue(res_real["ok"])
        self.assertTrue(started.wait(timeout=2.0))
        release.set()
        for _ in range(40):
            if not panel._chat_busy.is_set():
                break
            time.sleep(0.02)
        self.assertFalse(panel._chat_busy.is_set())
        self.assertEqual(panel.get_feed(after=0)["voice_state"]["state"], "idle")
        self.assertEqual(calls, ["Реальный тест"])

        # 5. nav.js opens 'live' on fresh launch (sessionStorage only) and live.js has send guards
        ui_dir = Path(__file__).resolve().parent.parent / "friday" / "ui" / "static" / "js"
        nav_src = (ui_dir / "nav.js").read_text(encoding="utf-8")
        live_src = (ui_dir / "live.js").read_text(encoding="utf-8")
        self.assertNotIn("localStorage.getItem('friday_tab')", nav_src)
        self.assertNotIn("localStorage.setItem('friday_tab'", nav_src)
        self.assertIn("sessionStorage.getItem('friday_tab')", nav_src)
        self.assertIn("let initialTab = 'live'", nav_src)
        self.assertIn("let _chatSending = false", live_src)
        self.assertIn("!ev.isComposing && !ev.repeat", live_src)


if __name__ == "__main__":
    unittest.main()
