"""Tests for First-Run Onboarding Wizard (config, routes, key verification, and UI wiring)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class OnboardingWizardTests(unittest.TestCase):
    def test_onboarding_config_persistence_in_env(self) -> None:
        import friday.config as cfg_pkg
        from friday.config import base as cfg_base
        from friday.config import ui as cfg_ui

        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("", encoding="utf-8")
            with (
                patch.object(cfg_pkg, "ENV_PATH", env_file),
                patch.object(cfg_base, "ENV_PATH", env_file),
                patch.dict(os.environ, {}, clear=False),
            ):
                os.environ.pop("FRIDAY_ONBOARDING_DONE", None)
                self.assertFalse(cfg_ui.is_onboarding_done())

                self.assertTrue(cfg_ui.save_onboarding_done(True))
                self.assertTrue(cfg_ui.is_onboarding_done())
                self.assertIn("FRIDAY_ONBOARDING_DONE=true", env_file.read_text(encoding="utf-8"))

                self.assertFalse(cfg_ui.save_onboarding_done(False))
                self.assertFalse(cfg_ui.is_onboarding_done())
                self.assertIn("FRIDAY_ONBOARDING_DONE=false", env_file.read_text(encoding="utf-8"))

    def test_state_payload_and_onboarding_complete_route(self) -> None:
        from friday.core import user_profile
        from friday.ui.panel_routes import state_settings

        panel_stub = SimpleNamespace(
            voice=None,
            agent=None,
            speaker=None,
            _find_native_gui_exe=lambda: None,
            _has_pywebview=lambda: False,
        )
        with (
            patch.object(state_settings, "is_onboarding_done", return_value=False),
            patch.object(state_settings, "google_auth_status", return_value={"authenticated": False}),
            patch.object(state_settings, "list_imap_accounts", return_value=[]),
            patch.object(state_settings, "is_spicetify_connected", return_value=False),
            patch.object(state_settings, "get_music_hub_state", return_value={"priority": ["spotify"]}),
            patch.object(state_settings, "ayugram_status", return_value={"connected_count": 0}),
            patch.object(state_settings, "telegram_bot_status", return_value={"running": False}),
            patch.object(state_settings, "tg_call_status", return_value={}),
            patch.object(state_settings, "list_installed_mcp", return_value={"count": 0, "connected_count": 0}),
            patch.object(state_settings, "list_plugins_status", return_value=[]),
            patch.object(state_settings, "list_input_devices", return_value=[]),
        ):
            payload = state_settings._build_state_payload(panel_stub)
        self.assertIn("onboarding_done", payload)
        self.assertFalse(payload["onboarding_done"])
        self.assertTrue(str(payload["extension_dir"]).endswith("browser_extension"))

        with tempfile.TemporaryDirectory() as tmp:
            prof_path = Path(tmp) / "user_profile.json"
            saved_prio: list[list[str]] = []
            with (
                patch.object(user_profile, "USER_PROFILE_PATH", prof_path),
                patch.object(state_settings, "save_onboarding_done", return_value=True) as mock_done,
                patch.object(state_settings, "get_music_priority", return_value=["spotify", "yandex_music", "vk_music"]),
                patch.object(state_settings, "save_music_priority", side_effect=lambda p: saved_prio.append(list(p))),
            ):
                user_profile.save_user_profile({"full_name": "Старое Имя", "phone": "+79990001122"})
                res = state_settings.handle_post(
                    panel_stub,
                    "/api/onboarding/complete",
                    {"done": True, "user_name": "Саша", "music_primary": "yandex_music"},
                )
                self.assertEqual(res, {"ok": True, "onboarding_done": True})
                mock_done.assert_called_once_with(True)
                prof_after = user_profile.load_user_profile()
                self.assertEqual(prof_after["full_name"], "Саша")
                self.assertEqual(prof_after["phone"], "+79990001122")
                self.assertEqual(saved_prio, [["yandex_music", "spotify", "vk_music"]])

    def test_onboarding_test_key_and_extension_folder(self) -> None:
        import httpx2
        from friday.ui.panel_routes import state_settings

        panel_stub = SimpleNamespace(voice=None, agent=None, speaker=None)

        empty_res = state_settings.handle_post(
            panel_stub,
            "/api/onboarding/test_key",
            {"provider": "gemini", "api_key": ""},
        )
        self.assertFalse(empty_res["ok"])

        captured_client_kwargs: list[dict] = []

        class _FakeClient:
            def __init__(self, **kwargs):
                captured_client_kwargs.append(kwargs)
                self._status = 200
                self._payload = b'{"models":[{"name":"m1"},{"name":"m2"}],"data":[{"id":"llama"}]}'
                self._text = ""

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url, **kwargs):
                return SimpleNamespace(
                    status_code=self._status,
                    content=self._payload,
                    text=self._text,
                    json=lambda: {"models": [{"name": "m1"}, {"name": "m2"}], "data": [{"id": "llama"}]},
                )

        with patch.object(httpx2, "Client", _FakeClient):
            gem_ok = state_settings.handle_post(
                panel_stub,
                "/api/onboarding/test_key",
                {"provider": "gemini", "api_key": "AIza-test", "proxy": "socks5://127.0.0.1:10808"},
            )
            self.assertTrue(gem_ok["ok"])
            self.assertEqual(gem_ok["models_count"], 2)
            self.assertEqual(captured_client_kwargs[-1].get("proxy"), "socks5://127.0.0.1:10808")

            groq_ok = state_settings.handle_post(
                panel_stub,
                "/api/onboarding/test_key",
                {"provider": "groq", "api_key": "gsk_test"},
            )
            self.assertTrue(groq_ok["ok"])
            self.assertEqual(groq_ok["models_count"], 1)

        class _RegionBlockedClient(_FakeClient):
            def get(self, url, **kwargs):
                return SimpleNamespace(
                    status_code=400,
                    content=b"User location is not supported for the API use.",
                    text="User location is not supported for the API use.",
                    json=lambda: {},
                )

        with patch.object(httpx2, "Client", _RegionBlockedClient):
            blocked = state_settings.handle_post(
                panel_stub,
                "/api/onboarding/test_key",
                {"provider": "gemini", "api_key": "AIza-test"},
            )
            self.assertFalse(blocked["ok"])
            self.assertIn("прокси", blocked["error"].lower())

        opened: list[str] = []
        with patch.object(os, "startfile", side_effect=lambda p: opened.append(p), create=True):
            ext_res = state_settings.handle_post(panel_stub, "/api/onboarding/open_extension_folder", {})
            self.assertTrue(ext_res["ok"])
            self.assertEqual(len(opened), 1)
            self.assertTrue(opened[0].endswith("browser_extension"))

    def test_onboarding_ui_bundle_and_html_wiring(self) -> None:
        from friday.ui import web_panel

        self.assertIn("onboarding.js", web_panel._JS_BUNDLE_ORDER)
        self.assertLess(
            web_panel._JS_BUNDLE_ORDER.index("onboarding.js"),
            web_panel._JS_BUNDLE_ORDER.index("app.js"),
        )
        html = (PROJECT_ROOT / "friday" / "ui" / "static" / "panel.html").read_text(encoding="utf-8")
        pi_py = (PROJECT_ROOT / "friday" / "core" / "profile_interview.py").read_text(encoding="utf-8")
        ob_js = (PROJECT_ROOT / "friday" / "ui" / "static" / "js" / "onboarding.js").read_text(encoding="utf-8")
        self.assertIn('id="onboardingModal"', html)
        self.assertIn('id="btnOpenOnboarding"', html)
        self.assertIn('id="obFishAudioBox"', html)
        self.assertIn('id="ob_fish_api_key"', html)
        self.assertIn('id="ob_fish_voice_id"', html)
        self.assertIn('id="ob_fish_model"', html)
        self.assertIn("obSyncTtsEngineUI", html)
        self.assertIn("obSyncTtsEngineUI", ob_js)
        self.assertIn('id="ob_stt_provider"', html)
        self.assertIn('id="obDeepgramBox"', html)
        self.assertIn('id="ob_deepgram_api_key"', html)
        self.assertIn("obSyncSttProviderUI", html)
        self.assertIn("obSyncSttProviderUI", ob_js)
        self.assertIn("ru-RU-SvetlanaNeural", html)
        self.assertIn("ru-RU-DmitryNeural", html)
        self.assertNotIn('id="btnLangToggle"', html)
        self.assertNotIn('id="ui_language"', html)
        self.assertNotIn('id="speech_language"', html)
        self.assertNotIn("data-ob-lang=", html)
        self.assertNotIn("ja-JP-NanamiNeural", html)
        self.assertNotIn("Саша", html)
        self.assertNotIn("Саша", pi_py)
        self.assertNotIn("fanfilm4k", html.lower())
        self.assertNotIn("fanfilm4k", pi_py.lower())
        self.assertTrue((PROJECT_ROOT / "friday" / "ui" / "static" / "js" / "onboarding.js").is_file())

    def test_frozen_autostart_command(self) -> None:
        import sys
        from friday.tools import autostart

        with (
            patch.object(sys, "frozen", True, create=True),
            patch.object(sys, "executable", r"C:\Apps\Friday\Friday.exe"),
        ):
            cmd = autostart.get_autostart_command()
        self.assertEqual(cmd, '"C:\\Apps\\Friday\\Friday.exe" --minimized')


if __name__ == "__main__":
    unittest.main()
