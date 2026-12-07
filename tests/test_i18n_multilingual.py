"""Unit and integration tests for multilingual i18n, STT/TTS, prompts, confirm gate, fast router, and Web Panel."""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock, patch


class I18nMultilingualTest(TestCase):
    def test_locale_discovery_parity_and_interpolation(self) -> None:
        from friday.i18n import detect_text_language, get_locale_pack, list_ui_languages, t

        langs = list_ui_languages()
        codes = [item["code"] for item in langs]
        self.assertIn("ru", codes)
        self.assertIn("en", codes)

        ru_pack = get_locale_pack("ru")
        en_pack = get_locale_pack("en")
        for section in ("meta", "island", "confirm", "voice", "fast", "ui"):
            self.assertIn(section, ru_pack)
            self.assertIn(section, en_pack)
        self.assertEqual(set(ru_pack["fast"]["replies"].keys()), set(en_pack["fast"]["replies"].keys()))
        self.assertEqual(set(ru_pack["ui"]["strings"].keys()), set(en_pack["ui"]["strings"].keys()))

        self.assertEqual(t("voice.test_phrase", lang="en", name="Friday"), "Hi! I'm Friday, voice check passed.")
        self.assertEqual(t("island.btn_yes", lang="en"), "Yes")
        self.assertEqual(t("island.btn_no", lang="ru"), "Нет")
        self.assertEqual(detect_text_language("turn up the volume"), "en")
        self.assertEqual(detect_text_language("сделай погромче"), "ru")

    def test_config_language_getters_and_savers(self) -> None:
        import friday.config as cfg_mod

        mem: dict[str, str] = {}

        def _fake_upsert(k: str, v: str) -> None:
            mem[k] = v
            os.environ[k] = v

        with patch.object(cfg_mod, "load_config", return_value=None), patch.object(
            cfg_mod, "_upsert_env_var", side_effect=_fake_upsert
        ), patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FRIDAY_UI_LANGUAGE", None)
            os.environ.pop("FRIDAY_SPEECH_LANGUAGE", None)
            self.assertEqual(cfg_mod.get_ui_language(), "ru")
            self.assertEqual(cfg_mod.get_speech_language(), "ru")

            self.assertEqual(cfg_mod.save_ui_language("en_US"), "en")
            self.assertEqual(cfg_mod.get_ui_language(), "en")
            self.assertEqual(cfg_mod.get_speech_language(), "en")

            self.assertEqual(cfg_mod.save_speech_language("auto"), "auto")
            self.assertEqual(cfg_mod.get_speech_language(), "auto")

            os.environ.pop("FRIDAY_UI_LANGUAGE", None)
            os.environ.pop("FRIDAY_SPEECH_LANGUAGE", None)

    def test_deepgram_and_groq_whisper_multilingual_params(self) -> None:
        from friday.core import groq_client as gc
        from friday.voice import deepgram_stt as dg

        with patch.object(dg, "get_speech_language", return_value="auto"), patch.object(
            dg, "get_ui_language", return_value="en"
        ):
            p_nova3 = dict(dg._build_listen_params("nova-3", None))
            self.assertEqual(p_nova3["language"], "multi")
            p_nova2 = dict(dg._build_listen_params("nova-2", None))
            self.assertEqual(p_nova2["language"], "en")

        with patch.object(dg, "get_speech_language", return_value="en"):
            p_en = dict(dg._build_listen_params("nova-3", None))
            self.assertEqual(p_en["language"], "en")

        captured: dict[str, dict[str, str]] = {}

        class _FakeResp:
            status_code = 200

            @staticmethod
            def json() -> dict[str, str]:
                return {"text": "open youtube"}

        class _FakeClient:
            def post(self, _url: str, **kwargs: object) -> _FakeResp:
                captured["data"] = dict(kwargs.get("data") or {})  # type: ignore[arg-type]
                return _FakeResp()

        with patch.object(gc, "_get_shared_client", return_value=_FakeClient()):
            with patch("friday.config.get_speech_language", return_value="auto"):
                out = gc.groq_transcribe_wav(b"RIFFdemo", api_key="gsk_test")
                self.assertEqual(out, "open youtube")
                self.assertNotIn("language", captured["data"])

            with patch("friday.config.get_speech_language", return_value="en"):
                gc.groq_transcribe_wav(b"RIFFdemo", api_key="gsk_test")
                self.assertEqual(captured["data"].get("language"), "en")

    def test_speaker_international_edge_and_gemini_voices(self) -> None:
        from friday.voice import speaker as sp

        with patch.object(sp, "get_tts_voice", return_value="en-US-AriaNeural"):
            self.assertEqual(sp._resolve_edge_voice(), "en-US-AriaNeural")
            self.assertEqual(sp._resolve_gemini_voice(), "Kore")

        with patch.object(sp, "get_tts_voice", return_value=""), patch(
            "friday.config.get_ui_language", return_value="en"
        ), patch("friday.config.get_assistant_gender", return_value="male"):
            self.assertEqual(sp._resolve_edge_voice(), "en-US-GuyNeural")

        # English text bypasses Cyrillic slang/yo rewriting
        self.assertEqual(sp._prepare_russian_pronunciation("Open YouTube and Spotify"), "Open YouTube and Spotify")

    def test_persona_agent_and_confirm_gate_english_mode(self) -> None:
        from friday.core import confirm_gate as cg
        from friday.core import persona as pr

        en_hdr = pr.build_persona_header(name="Пятница", style="main", lang="en")
        self.assertIn("You are Friday", en_hdr)
        self.assertEqual(pr.enforce_assistant_gender("I opened YouTube.", gender="female"), "I opened YouTube.")

        with patch("friday.core.agent.get_ui_language", return_value="en"), patch(
            "friday.core.agent.get_speech_language", return_value="en"
        ), patch("friday.core.agent.get_assistant_name", return_value="Пятница"):
            from friday.core.agent import FridayAgent

            with patch("friday.core.agent.get_api_keys", return_value=["AIzaFakeKey123456"]):
                ag = FridayAgent(persist_history=False)
                cfg = ag.build_config()
                sys_txt = str(cfg.system_instruction)
                self.assertIn("LANGUAGE RULE: Reply naturally in English", sys_txt)
                self.assertIn("Current local date and time:", sys_txt)

        gate = cg.ConfirmationGate()
        gate._pending = {
            "id": "abc1",
            "action_kind": "test",
            "title": "Confirm?",
            "detail": "",
            "created_at": 0.0,
            "expires_at": 9999999999.0,
            "timeout_sec": 35.0,
            "event": MagicMock(),
            "approved": False,
            "resolved_status": "timeout",
        }
        with patch("friday.config.get_ui_language", return_value="en"):
            res = gate.try_resolve_voice("Friday, yes confirm")
            self.assertTrue(res and res["approved"])

    def test_data_driven_multilingual_fast_router(self) -> None:
        from friday.core import fast_router as fr

        with patch.object(fr, "control_system_media", return_value={"status": "ok"}) as m_vol:
            rep = fr.try_fast_route("Hey Friday, volume up")
        m_vol.assert_called_once_with("volume_up", steps=3)
        self.assertEqual(rep, "Louder.")

        with patch.object(fr, "control_music", return_value={"status": "ok"}) as m_mus:
            rep2 = fr.try_fast_route("Friday, pause")
        m_mus.assert_called_once_with("pause")
        self.assertEqual(rep2, "Paused.")

        with patch.object(fr, "set_master_volume", return_value=True) as m_pct:
            rep3 = fr.try_fast_route("set volume to 40%")
        m_pct.assert_called_once_with(0.4)
        self.assertEqual(rep3, "Volume set to 40%.")

        with patch.object(fr, "set_reminder", return_value={"status": "ok"}) as m_tm:
            rep4 = fr.try_fast_route("set a timer for 5 minutes")
        m_tm.assert_called_once()
        self.assertEqual(m_tm.call_args.kwargs["seconds"], 300)
        self.assertIn("5 minutes", rep4 or "")

        with patch.object(fr, "take_screenshot", return_value={"status": "ok"}) as m_shot:
            rep5 = fr.try_fast_route("take a screenshot")
        m_shot.assert_called_once_with(active_window=False)
        self.assertEqual(rep5, "Screenshot saved.")

        rep6 = fr.try_fast_route("what time is it")
        self.assertTrue((rep6 or "").startswith("It is "))

    def test_web_panel_language_endpoints_and_html_ssr(self) -> None:
        from friday.ui import web_panel as wp_mod
        from friday.ui.panel_routes import state_settings as ss_mod
        from friday.ui.web_panel import WebControlPanel

        cur_ui = {"lang": "ru"}
        cur_sp = {"lang": ""}

        def _get_ui() -> str:
            return cur_ui["lang"]

        def _save_ui(val: str) -> str:
            cur_ui["lang"] = "en" if str(val).startswith("en") else "ru"
            return cur_ui["lang"]

        def _get_sp() -> str:
            return cur_sp["lang"] or cur_ui["lang"]

        def _save_sp(val: str) -> str:
            cur_sp["lang"] = str(val or "")
            return _get_sp()

        panel = WebControlPanel(port=0)
        panel.start()
        self.assertIsNotNone(panel._server)
        port = panel._server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        try:
            with (
                patch.object(ss_mod, "get_ui_language", side_effect=_get_ui),
                patch.object(ss_mod, "save_ui_language", side_effect=_save_ui),
                patch.object(ss_mod, "get_speech_language", side_effect=_get_sp),
                patch.object(ss_mod, "save_speech_language", side_effect=_save_sp),
                patch.object(wp_mod, "get_ui_language", side_effect=_get_ui),
            ):
                req = urllib.request.Request(
                    f"{base}/api/language",
                    data=json.dumps({"ui_language": "en"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    resp = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(resp["ok"])
                    self.assertEqual(resp["ui_language"], "en")
                    self.assertIn("text_map", resp["i18n"])

                with urllib.request.urlopen(f"{base}/api/state", timeout=5) as r:
                    st = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(st["ui_language"], "en")
                    self.assertTrue(len(st["ui_languages"]) >= 2)
                    self.assertTrue(len(st["speech_languages"]) >= 10)

                html_en = wp_mod._render_panel_html()
                self.assertIn('<html lang="en">', html_en)
                self.assertIn("window.__INITIAL_I18N__=", html_en)
                self.assertIn("data-brand-name>Friday<", html_en)
        finally:
            panel.stop()

    def test_turn_language_lock_and_english_prompts(self) -> None:
        import friday.core.agent as ag_mod
        import friday.core.groq_runner as gr_mod
        from friday.core.agent import FridayAgent, _detect_turn_language

        self.assertEqual(_detect_turn_language("Look"), "en")
        self.assertEqual(_detect_turn_language("How are you?"), "en")
        self.assertEqual(_detect_turn_language("Hola"), "en")
        self.assertEqual(_detect_turn_language("Friday, open brave"), "en")
        self.assertEqual(_detect_turn_language("открой brave"), "ru")
        self.assertEqual(_detect_turn_language("Friday, открой brave"), "ru")

        with (
            patch.object(ag_mod, "get_ui_language", return_value="ru"),
            patch.object(ag_mod, "get_speech_language", return_value="auto"),
            patch.object(ag_mod, "_build_live_context_snippet", return_value=""),
            patch.object(ag_mod, "format_memories_for_prompt", return_value=""),
            patch.object(ag_mod, "format_routines_for_prompt", return_value=""),
            patch.object(ag_mod, "load_profile_md", return_value=""),
            patch.object(gr_mod, "get_ui_language", return_value="ru"),
        ):
            ag = FridayAgent(api_key="", persist_history=False)
            ag._current_user_text = "How are you?"
            cfg_en = str(ag.build_config().system_instruction or "")
            self.assertIn("TURN LANGUAGE LOCK", cfg_en)
            self.assertIn("Web booking, maps", cfg_en)
            self.assertIn("TURN LANGUAGE LOCK", ag._build_direct_system_prompt())
            self.assertIn("TURN LANGUAGE LOCK", gr_mod.build_groq_system_prompt(ag))

            ag._current_user_text = "открой хром"
            cfg_ru = str(ag.build_config().system_instruction or "")
            self.assertIn("Протокол веб-записи", cfg_ru)
            self.assertNotIn("TURN LANGUAGE LOCK", cfg_ru)

    def test_dialog_window_streams_once_without_duplication(self) -> None:
        from friday.voice.listener import VoiceListener

        src = Path("friday/voice/listener.py").read_text(encoding="utf-8")
        marker = "if not self._dg_live_armed and self._dialog_until > now_mono:"
        idx = src.find(marker)
        self.assertGreater(idx, 0)
        block = src[idx : idx + 520]
        self.assertIn("always_stream=True", block)
        self.assertIn("continue", block)

        vl = VoiceListener.__new__(VoiceListener)
        vl._busy = False
        vl._recording = False
        vl._training_paused = False
        vl.speaker = MagicMock(is_speaking=False, seconds_since_speech=0.60, recent_spoken_text="")
        vl._dg_lock = __import__("threading").Lock()
        vl._dialog_until = 9999999999.0
        vl._dg_live_armed = False
        vl._dg_armed_until = 0.0
        vl._dg_wake_interim_streak = 0
        vl._dg_pending_parts = []
        vl._dg_live_latest_cmd = ""
        vl._dg_last_text = ""
        vl._dg_last_speech_ts = 0.0
        vl._dg_flush_timer = None
        vl._cancel_dg_flush_timer = lambda: None
        vl._wake_words = ["friday", "пятница"]
        vl._verify_owner_voice = MagicMock(return_value=True)
        statuses: list[str] = []
        vl._emit_status = statuses.append

        with (
            patch("friday.voice.listener.has_pending_power_action", return_value=False),
            patch("friday.voice.listener.get_audio_mode", return_value="speakers"),
            patch("friday.voice.listener.duck_audio"),
        ):
            vl._on_dg_live_result("tell me a joke", is_final=False, speech_final=False)

        self.assertTrue(vl._dg_live_armed)
        self.assertTrue(any("tell me a joke" in s for s in statuses))

    def test_island_achromatic_accent_keeps_semantic_color_and_web_task_callbacks(self) -> None:
        from friday.ui.island import DynamicIsland, _is_achromatic
        from friday.ui.overlay import FridayOverlay
        import friday.ui.web_panel as wp_mod

        self.assertTrue(_is_achromatic((228, 228, 231)))
        self.assertTrue(_is_achromatic((255, 255, 255)))
        self.assertFalse(_is_achromatic((56, 189, 248)))

        isl = DynamicIsland()
        s = isl._scale
        w, h, lines = isl._compute_layout("dialog", "", 0.0)
        self.assertLess(w, 160.0 * s)
        self.assertLess(h, 34.0 * s)
        self.assertEqual(lines, [])

        img = isl.render_frame_image(
            "dialog",
            lines,
            int(round(w)),
            int(round(h)),
            0.5,
            0.0,
            audio_level=0.6,
            appearance={"accent": "#e4e4e7", "island_accent": ""},
        )
        px = img.load()
        has_vivid_cyan = False
        for y in range(img.height):
            for x in range(img.width):
                r, g, b, a = px[x, y]
                if a > 120 and (b - r) >= 40:
                    has_vivid_cyan = True
                    break
            if has_vivid_cyan:
                break
        self.assertTrue(has_vivid_cyan)

        img_white = isl.render_frame_image(
            "dialog",
            lines,
            int(round(w)),
            int(round(h)),
            0.5,
            0.0,
            audio_level=0.6,
            appearance={"accent": "#e4e4e7", "island_accent": "#ffffff"},
        )
        px_w = img_white.load()
        has_pure_white = False
        for y in range(img_white.height):
            for x in range(img_white.width):
                r, g, b, a = px_w[x, y]
                if a > 120 and r >= 235 and g >= 235 and b >= 235 and (max(r, g, b) - min(r, g, b)) <= 12:
                    has_pure_white = True
                    break
            if has_pure_white:
                break
        self.assertTrue(has_pure_white)

        ov = FridayOverlay.__new__(FridayOverlay)
        ov.island = MagicMock()
        ov.show_voice_badge("Thinking...")
        ov.island.show.assert_called_with("thinking", "Thinking...", auto_hide_ms=0)
        ov.show_voice_badge("🎙 Listening...")
        ov.island.show.assert_called_with("listening", "🎙 Listening...", auto_hide_ms=20000)

        started: list[str] = []
        ended: list[tuple[str, bool]] = []
        fake_agent = MagicMock(is_cancelled=False)
        fake_agent.ask.return_value = "Doing fine!"
        panel = wp_mod.WebControlPanel(
            agent=fake_agent,
            on_task_start=started.append,
            on_task_end=lambda r, c: ended.append((r, c)),
        )
        panel._run_web_command("How are you?")
        self.assertEqual(started, ["How are you?"])
        self.assertEqual(ended, [("Doing fine!", False)])
