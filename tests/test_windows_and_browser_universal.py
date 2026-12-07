"""Stage 5 contract tests: browser iframe fullscreen, multi-browser/DPI/Recall, quiet prompt stripping, desktop & installer."""

from __future__ import annotations

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image


class WindowsAndBrowserUniversalTests(unittest.TestCase):
    def test_browser_fullscreen_fast_route_accepts_standalone_series_and_blocks_titles(self) -> None:
        from friday.core import fast_router as fr
        from friday.core.fast_routes.browser_media import route_browser_tabs_and_video

        dispatched: list[str] = []

        def _fake_dispatch(intent: str, _low: str, _on_step: object = None, **_kw: object) -> str | None:
            dispatched.append(intent)
            if intent == "fullscreen_on":
                return "Во весь экран."
            return None

        with (
            patch.object(fr, "is_plugin_enabled", side_effect=lambda pid: pid == "browser_bridge"),
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(fr, "_dispatch_intent", side_effect=_fake_dispatch),
        ):
            for phrase in (
                "сделай сериал на весь экран",
                "разверни фильм во весь экран",
                "включи полный экран",
                "поставь на весь экран",
            ):
                dispatched.clear()
                reply = route_browser_tabs_and_video(fr, phrase, None)
                self.assertEqual(reply, "Во весь экран.", msg=f"Expected fullscreen reply for {phrase!r}")
                self.assertEqual(dispatched, ["fullscreen_on"])

            for phrase in (
                "включи сериал пацаны на весь экран",
                "включи 3 серию на весь экран",
                "открой ютуб и сделай на весь экран",
            ):
                dispatched.clear()
                reply = route_browser_tabs_and_video(fr, phrase, None)
                self.assertNotIn("fullscreen_on", dispatched, msg=f"Did not expect fullscreen_on for {phrase!r}")
                self.assertIsNone(reply)

    def test_browser_extension_cdp_user_gesture_and_double_click(self) -> None:
        bg_txt = Path("browser_extension/background.js").read_text(encoding="utf-8")
        pa_txt = Path("browser_extension/player_agent.js").read_text(encoding="utf-8")
        ds_txt = Path("browser_extension/dom_scanner.js").read_text(encoding="utf-8")

        self.assertIn("totalClicks >= 2", bg_txt)
        self.assertIn("clickCount: 1", bg_txt)
        self.assertIn("clickCount: 2", bg_txt)
        self.assertIn("browser://newtab", bg_txt)
        self.assertIn("opera://startpage", bg_txt)

        self.assertIn("async function cdpRequestIframeFullscreen", pa_txt)
        self.assertIn("Page.createIsolatedWorld", pa_txt)
        self.assertIn("userGesture: true", pa_txt)
        self.assertIn("cdp_user_gesture", pa_txt)

        self.assertIn("collectIframes", ds_txt)
        self.assertIn("wantHost", ds_txt)

    def test_multi_browser_and_telegram_desktop_aliases(self) -> None:
        from friday.core.fast_routes.i18n_dispatch import _EN_APP_MAP
        from friday.tools import browser_bridge as bb
        from friday.tools.windows_manager import APP_ALIASES

        for key in ("телега", "телеграм", "тг", "telegram"):
            self.assertIn("telegram.exe", APP_ALIASES[key]["processes"])
            self.assertIn("ayugram.exe", APP_ALIASES[key]["processes"])
        self.assertEqual(APP_ALIASES["аюграм"]["processes"], ["ayugram.exe"])

        for key in ("brave", "chrome", "хром", "edge", "эдж", "yandex", "яндекс", "opera", "опера", "firefox", "фаерфокс"):
            self.assertTrue(APP_ALIASES[key].get("is_browser"), msg=f"{key} should have is_browser=True")

        for en_k in ("edge", "firefox", "opera", "yandex"):
            self.assertIn(en_k, _EN_APP_MAP)

        with (
            patch.object(bb, "is_bridge_connected", return_value=True),
            patch.object(bb, "list_open_windows", return_value=[]),
            patch.object(bb._BRIDGE, "call", return_value={"status": "reused", "tab_id": 7}) as m_call,
        ):
            res = bb.browser_open_url("https://example.com", browser_name="edge")
            self.assertEqual(res.get("tab_id"), 7)
            m_call.assert_called_once()

    def test_multimonitor_screenshot_and_recall_and_short_path(self) -> None:
        from friday.core import recall as rc
        from friday.tools import pc_controls as pc
        from friday.tools.win32_utils import to_windows_short_path

        captured_grab: dict[str, object] = {}

        def _fake_grab(bbox: object = None, all_screens: bool = False) -> Image.Image:
            captured_grab["bbox"] = bbox
            captured_grab["all_screens"] = all_screens
            return Image.new("RGB", (64, 64), (10, 20, 30))

        with tempfile.TemporaryDirectory() as td:
            with (
                patch.object(pc.win32gui, "GetForegroundWindow", return_value=123),
                patch.object(pc.win32gui, "GetWindowRect", return_value=(-1280, 0, -20, 720)),
                patch.object(pc.win32gui, "GetWindowText", return_value="Secondary"),
                patch.object(pc.ImageGrab, "grab", side_effect=_fake_grab),
                patch.object(pc, "_copy_pil_to_clipboard", return_value=False),
            ):
                res = pc.take_screenshot(active_window=True, save_dir=Path(td), copy_clipboard=False)
                self.assertEqual(res["status"], "ok")
                self.assertEqual(captured_grab["bbox"], (-1280, 0, -20, 720))
                self.assertTrue(captured_grab["all_screens"])

        for bproc in ("brave.exe", "chrome.exe", "msedge.exe", "browser.exe", "opera.exe", "firefox.exe"):
            self.assertIn(bproc, rc._BROWSER_PROCS)

        with (
            patch.object(rc.win32gui, "IsWindowVisible", return_value=True),
            patch.object(rc.win32gui, "GetWindowRect", return_value=(1920, 0, 3200, 720)),
            patch.object(rc, "get_monitor_ltrb_for_hwnd", return_value=(1920, 0, 3200, 720)),
        ):
            self.assertTrue(rc._is_fullscreen_window(456))

        ascii_path = Path("friday/selftest.py")
        self.assertEqual(to_windows_short_path(ascii_path), str(ascii_path))
        with tempfile.TemporaryDirectory(prefix="пятница_тест_") as td_ru:
            short = to_windows_short_path(Path(td_ru))
            self.assertTrue(Path(short).exists())

    def test_quiet_prompt_stripping_for_unconfigured_integrations(self) -> None:
        from friday.core import agent as ag_mod
        from friday.core import agent_prompts as ap
        from friday.core.plugin_manager import reset_plugin_manager_for_tests

        with tempfile.TemporaryDirectory() as tmp_dir:
            reset_plugin_manager_for_tests(Path(tmp_dir) / "plugins_state.json")
            try:
                self.assertEqual(ap.filter_system_prompt_for_plugins(ap.SYSTEM_PROMPT, is_en=False), ap.SYSTEM_PROMPT)

                with (
                    patch("friday.config.DATA_DIR", Path(tmp_dir)),
                    patch("friday.config.get_telegram_api_id", return_value=0),
                    patch("friday.config.get_telegram_api_hash", return_value=""),
                    patch("friday.config.get_telegram_bot_token", return_value=""),
                ):
                    stripped = ap.filter_system_prompt_for_plugins(
                        ap.SYSTEM_PROMPT,
                        is_en=False,
                        strip_unconfigured=True,
                    )
                    self.assertNotIn("3. AyuGram", stripped)
                    self.assertNotIn('action="phone"', stripped)
                    self.assertNotIn("mcp_list", stripped)
                    self.assertNotIn("ОТКЛЮЧЁННЫЕ МОДУЛИ", stripped)
                    self.assertIn("browser(", stripped)
                    self.assertIn("media(", stripped)
                    self.assertIn("recall_search", stripped)
                    self.assertIn("engineer_run", stripped)

                    fake_ag = SimpleNamespace(_current_user_text="сделай сайт", _rolling_summary="", _recent_action_notes=[])
                    with (
                        patch.object(ag_mod, "get_ui_language", return_value="ru"),
                        patch.object(ag_mod, "_build_live_context_snippet", return_value=""),
                        patch.object(ag_mod, "format_memories_for_prompt", return_value=""),
                    ):
                        compact = ap.build_compact_tool_prompt(fake_ag, char_budget=4800)
                    self.assertNotIn("4) `ayugram`", compact)
                    self.assertNotIn("mcp_list", compact)
                    self.assertIn("engineer_run", compact)
                    self.assertIn("recall_search", compact)
            finally:
                reset_plugin_manager_for_tests(None)

    def test_desktop_app_win10_guard_and_selftest_optional_vosk(self) -> None:
        rust_txt = Path("desktop_app/src/main.rs").read_text(encoding="utf-8")
        self.assertIn("if hr == 0 {", rust_txt)
        self.assertNotIn('.expect("Failed to build WebView2 settings view")', rust_txt)

        launcher_txt = Path("launch_friday.pyw").read_text(encoding="utf-8")
        self.assertNotIn("ctypes.windll", launcher_txt)
        self.assertIn('WinDLL("user32")', launcher_txt)
        self.assertIn("webbrowser.open(PANEL_URL)", launcher_txt)

        bat_txt = Path("install.bat").read_text(encoding="utf-8")
        self.assertIn("--prefer-binary", bat_txt)

        spec_txt = Path("friday/selftest.py").read_text(encoding="utf-8")
        self.assertIn("to_windows_short_path(VOSK_MODEL_DIR)", spec_txt)
        self.assertIn("optional Vosk wake model not found", spec_txt)


if __name__ == "__main__":
    unittest.main()
