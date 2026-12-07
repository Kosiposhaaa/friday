"""Tests for 5-part UX Polish Update: audio auto-switch, voiceprint fixes, profile interview, diagnostics, typo retry, and UI."""

from __future__ import annotations

import queue
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class UxPolishAndAudioSwitchTests(unittest.TestCase):
    def test_output_autoswitch_only_reinits_on_endpoint_change(self) -> None:
        from friday.voice import audio_devices

        reinit_calls: list[bool] = []
        endpoints = iter([("dev-1", "Speakers"), ("dev-1", "Speakers"), ("dev-2", "AirPods")])

        with (
            patch.object(audio_devices, "_LAST_RENDER_ENDPOINT_ID", None),
            patch.object(audio_devices, "_LAST_RENDER_CHECK_MONO", 0.0),
            patch.object(audio_devices, "get_default_audio_endpoint", side_effect=lambda flow="render": next(endpoints)),
            patch.object(audio_devices, "_reinit_portaudio", side_effect=lambda: (reinit_calls.append(True), True)[1]),
        ):
            # First call only records baseline
            self.assertFalse(audio_devices.refresh_portaudio_if_output_changed(force=True))
            self.assertEqual(reinit_calls, [])

            # Same endpoint -> no reinit
            self.assertFalse(audio_devices.refresh_portaudio_if_output_changed(force=True))
            self.assertEqual(reinit_calls, [])

            # Changed endpoint -> reinit once
            self.assertTrue(audio_devices.refresh_portaudio_if_output_changed(force=True))
            self.assertEqual(reinit_calls, [True])

    def test_audio_watcher_follows_default_mic_with_onetime_hint_and_respects_pinned_mic(self) -> None:
        from friday.voice import audio_devices

        with tempfile.TemporaryDirectory() as tmp:
            hints_path = Path(tmp) / "ui_hints.json"
            restarts: list[object] = []
            notified: list[tuple[str, bool]] = []
            voice_stub = SimpleNamespace(
                _recording=False,
                _training_paused=False,
                restart_stream=lambda dev: restarts.append(dev),
            )
            watcher = audio_devices.AudioDeviceWatcher(
                voice=voice_stub,
                on_mic_switched=lambda name, show_hint: notified.append((name, show_hint)),
            )

            cap_seq = iter(
                [
                    ("cap-1", "Built-in Mic"),
                    ("cap-2", "Headset USB Mic"),
                    ("cap-3", "Bluetooth Buds"),
                    ("cap-4", "Another Mic"),
                ]
            )
            pinned_state = {"val": None}

            with (
                patch.object(audio_devices, "UI_HINTS_PATH", hints_path),
                patch.object(audio_devices, "refresh_portaudio_if_output_changed", return_value=False),
                patch.object(audio_devices, "_reinit_portaudio", return_value=True),
                patch.object(audio_devices, "get_mic_device", side_effect=lambda: pinned_state["val"]),
                patch.object(audio_devices, "get_default_audio_endpoint", side_effect=lambda flow="capture": next(cap_seq)),
            ):
                # Baseline poll
                self.assertFalse(watcher.poll_once())
                self.assertEqual(restarts, [])

                # First switch -> restarts + emits one-time hint=True
                self.assertTrue(watcher.poll_once())
                self.assertEqual(restarts, [None])
                self.assertEqual(notified, [("Headset USB Mic", True)])

                # Second switch -> restarts + hint=False (non-spammy!)
                self.assertTrue(watcher.poll_once())
                self.assertEqual(restarts, [None, None])
                self.assertEqual(notified, [("Headset USB Mic", True), ("Bluetooth Buds", False)])

                # Now user pinned desktop mic index 2 -> must NOT switch away
                pinned_state["val"] = 2
                self.assertFalse(watcher.poll_once())
                self.assertEqual(len(restarts), 2)

    def test_voiceprint_dead_mic_early_abort_and_quiet_mic_sensitivity(self) -> None:
        import numpy as np
        from friday.voice import voiceprint_session as vs

        self.assertEqual(len(vs.WIZARD_STEPS), 5)
        self.assertGreater(len(vs.WIZARD_STEPS[0]["phrase"]), 45)
        self.assertEqual(vs.compute_voiceprint_quality(0), (0, ""))
        self.assertEqual(vs.compute_voiceprint_quality(4, 5), (86, "Отличный"))
        self.assertEqual(vs.compute_voiceprint_quality(5, 5), (97, "Максимум"))

        # 1) Dead mic (zeros / silence): must abort quickly as dead_mic, NOT hang forever
        class _DeadStream:
            def __init__(self, push_fn):
                self._stop = threading.Event()
                self._th = threading.Thread(target=self._run, args=(push_fn,), daemon=True)
                self._th.start()

            def _run(self, push_fn):
                silent = b"\x00\x00" * 1600
                while not self._stop.is_set():
                    push_fn(silent)
                    self._stop.wait(0.01)

            def stop(self):
                self._stop.set()

            def close(self):
                self._stop.set()

        cancel_ev = threading.Event()
        with patch.object(vs, "_open_capture_stream", side_effect=lambda cb: _DeadStream(cb)):
            pcm, vsec, ok, reason = vs._capture_single_phrase_detailed(
                max_wait_sec=7.5,
                max_speech_sec=6.0,
                cancel_event=cancel_ev,
            )
        self.assertFalse(ok)
        self.assertEqual(pcm, b"")
        self.assertEqual(vsec, 0.0)
        self.assertEqual(reason, "dead_mic")

        # 2) Quiet mic (~RMS 50) after 3 ambient chunks (~RMS 12): should trigger & capture!
        class _QuietSpeechStream:
            def __init__(self, push_fn):
                self._stop = threading.Event()
                t = threading.Thread(target=self._run, args=(push_fn,), daemon=True)
                t.start()

            def _run(self, push_fn):
                amb = (np.ones(1600, dtype=np.int16) * 12).tobytes()
                sp = (np.sin(np.linspace(0, 40, 1600)) * 75).astype(np.int16).tobytes()  # RMS ~53
                seq = [amb, amb, amb] + [sp] * 8 + [amb] * 9
                for chunk in seq:
                    if self._stop.is_set():
                        break
                    push_fn(chunk)
                    self._stop.wait(0.01)

            def stop(self):
                self._stop.set()

            def close(self):
                self._stop.set()

        with patch.object(vs, "_open_capture_stream", side_effect=lambda cb: _QuietSpeechStream(cb)):
            pcm_q, vsec_q, ok_q, reason_q = vs._capture_single_phrase_detailed(
                max_wait_sec=5.0,
                max_speech_sec=6.0,
                cancel_event=threading.Event(),
            )
        self.assertTrue(ok_q)
        self.assertEqual(reason_q, "ok")
        self.assertGreater(len(pcm_q), 0)
        self.assertGreaterEqual(vsec_q, 0.6)

        # 3) Empty stream (no chunks pushed): must hit max_wait_sec instead of hanging
        class _EmptyStream:
            def stop(self):
                return

            def close(self):
                return

        with patch.object(vs, "_open_capture_stream", side_effect=lambda cb: _EmptyStream()):
            pcm_e, _v, ok_e, reason_e = vs._capture_single_phrase_detailed(
                max_wait_sec=0.35,
                max_speech_sec=2.0,
                cancel_event=threading.Event(),
            )
        self.assertFalse(ok_e)
        self.assertEqual(pcm_e, b"")
        self.assertIn(reason_e, {"too_quiet", "dead_mic"})

    def test_profile_interview_zero_token_builder_and_route(self) -> None:
        from friday.core import memory as mem_mod
        from friday.core import user_profile as up_mod
        from friday.core.profile_interview import build_profile_md_from_answers
        from friday.ui.panel_routes import chat_workspace

        md = build_profile_md_from_answers(
            {
                "name": "Саша",
                "tone": "witty",
                "occupation": "Python, игры, фильмы",
                "media_sites": "fanfilm4k, Spotify",
                "city": "Алматы",
                "avoid": "длинных лекций",
            }
        )
        self.assertIn("Саша", md)
        self.assertIn("fanfilm4k", md)
        self.assertIn("юмор", md)
        self.assertLessEqual(len(md), 700)

        with tempfile.TemporaryDirectory() as tmp:
            p_path = Path(tmp) / "profile.md"
            up_path = Path(tmp) / "user_profile.json"
            with (
                patch.object(mem_mod, "PROFILE_PATH", p_path),
                patch.object(up_mod, "USER_PROFILE_PATH", up_path),
            ):
                res = chat_workspace.handle_post(
                    SimpleNamespace(),
                    "/api/profile/interview_build",
                    {"answers": {"name": "Саша", "city": "Москва", "tone": "concise"}, "save": True},
                )
                self.assertTrue(res["ok"])
                self.assertTrue(res["saved"])
                self.assertIn("Саша", p_path.read_text(encoding="utf-8"))
                self.assertEqual(up_mod.load_user_profile()["full_name"], "Саша")

    def test_diagnostics_report_scrubs_secrets_and_routes_work(self) -> None:
        from friday.core import diagnostics
        from friday.ui.panel_routes import state_settings, voice_audio

        raw_leak = (
            "GEMINI_API_KEY=AIzaSyDummySecretValue1234567890\n"
            "GROQ_API_KEY=gsk_1234567890abcdefg\n"
            "OPENAI_KEY=sk-proj-secret1234567890abcd\n"
            "Authorization: Bearer super_secret_token_999\n"
            "TG_BOT=bot1234567:AAHSecretBotTokenValue99\n"
            "proxy=socks5://myuser:mypass123@127.0.0.1:10808\n"
        )
        scrubbed = diagnostics.sanitize_diagnostics_text(raw_leak)
        for bad in ("AIzaSyDummySecretValue", "gsk_1234567890", "sk-proj-secret", "super_secret_token", "AAHSecretBotToken", "mypass123"):
            self.assertNotIn(bad, scrubbed)

        with (
            patch.object(diagnostics, "read_recent_logs", return_value=[raw_leak]),
            patch.object(diagnostics, "get_default_audio_endpoint", return_value=("id", "Realtek Audio")),
            patch.object(diagnostics, "get_proxy_url", return_value="socks5://alice:secretpw@127.0.0.1:10808"),
        ):
            rep = state_settings.handle_get(SimpleNamespace(voice=None), "/api/diagnostics/report", {})
            self.assertTrue(rep["ok"])
            self.assertNotIn("secretpw", rep["report"])
            self.assertNotIn("AIzaSyDummySecretValue", rep["report"])
            self.assertIn("127.0.0.1:10808", rep["report"])

        with patch.object(voice_audio, "probe_mic_level_rms", return_value={"ok": True, "rms": 120, "level_pct": 25, "status": "ok"}):
            mic_res = voice_audio.handle_get(SimpleNamespace(), "/api/mic/level", {"device": ["1"]})
            self.assertTrue(mic_res["ok"])
            self.assertEqual(mic_res["rms"], 120)

    def test_site_recipes_returns_typo_retry_hint_on_zero_results(self) -> None:
        from friday.tools import site_recipes

        search_page = {
            "url": "https://fanfilm4k.example/",
            "title": "FanFilm4K",
            "elements_text": 'input placeholder="Поиск"',
        }
        empty_results_page = {
            "url": "https://fanfilm4k.example/?do=search&story=foo",
            "title": "Поиск",
            "elements_text": "button Войти",
        }
        with (
            patch.object(site_recipes, "load_site_recipes", return_value={}),
            patch.object(site_recipes, "save_site_recipes"),
            patch.object(site_recipes, "browser_list_tabs", return_value={"tabs": []}),
            patch.object(site_recipes, "browser_open_url", return_value={"status": "ok", "tab_id": 1, "page": search_page}),
            patch.object(site_recipes, "browser_scan_page", return_value=empty_results_page),
            patch.object(site_recipes, "_find_search_input", return_value={"ref": "el_1", "text": "Поиск"}),
            patch.object(site_recipes, "browser_type", return_value={"status": "ok", "page": empty_results_page}),
            patch.object(site_recipes, "_poll_scan", return_value=empty_results_page),
            patch.object(site_recipes, "_find_best_link", return_value=None),
        ):
            res = site_recipes.run_site_media_recipe(
                url="https://fanfilm4k.example/",
                query="игра пестолов",
                autoplay=False,
                fullscreen=False,
            )
        self.assertEqual(res["status"], "fallback_needed")
        self.assertEqual(res["step"], "find_result_link")
        self.assertIn("retry_hint", res)
        self.assertIn("опечат", res["retry_hint"].lower())
        self.assertIn("fanfilm4k.example", res["retry_hint"])

    def test_panel_html_contains_new_ux_elements(self) -> None:
        html = (PROJECT_ROOT / "friday" / "ui" / "static" / "panel.html").read_text(encoding="utf-8")
        for marker in (
            'id="liveStarterGrid"',
            'id="btnToggleProfileInterview"',
            'id="profileInterviewDrawer"',
            'id="btnCopyDiagReport"',
            'data-ob-mode="quick"',
            'data-ob-mode="full"',
            'id="obOllamaBanner"',
            'id="obBtnMicProbe"',
            'id="ob_pi_preview"',
        ):
            self.assertIn(marker, html)

    def test_desktop_app_taskbar_icon_and_installer_wiring(self) -> None:
        import io
        from PIL import Image
        from friday.ui.tray import build_friday_ico_bytes

        ico_bytes = build_friday_ico_bytes()
        img = Image.open(io.BytesIO(ico_bytes))
        sizes = getattr(img.info, "get", lambda _k, _d=None: set())("sizes") or set()
        self.assertIn((256, 256), sizes)
        self.assertIn((32, 32), sizes)
        self.assertIn((16, 16), sizes)

        build_rs = (PROJECT_ROOT / "desktop_app" / "build.rs").read_text(encoding="utf-8")
        self.assertIn("friday_icon.res", build_rs)
        self.assertIn("cargo:rustc-link-arg-bin=friday-settings=", build_rs)

        main_rs = (PROJECT_ROOT / "desktop_app" / "src" / "main.rs").read_text(encoding="utf-8")
        self.assertIn("SetCurrentProcessExplicitAppUserModelID", main_rs)
        self.assertIn("apply_window_icon", main_rs)
        self.assertIn("SetClassLongPtrW", main_rs)

        iss_txt = (PROJECT_ROOT / "scripts" / "friday_setup.iss").read_text(encoding="utf-8")
        self.assertIn("friday_icon.ico", iss_txt)


if __name__ == "__main__":
    unittest.main()
