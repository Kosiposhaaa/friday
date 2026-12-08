"""Regression & unit tests for Semantic Clipboard (X5), Screen Region (S2), File Search & Zero-Flash UI."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

from PIL import Image


class NewFeaturesTest(unittest.TestCase):
    def test_semantic_clipboard_local_llm_undo_and_fast_routes(self) -> None:
        from friday.core import fast_router as fr
        from friday.tools import semantic_clipboard as sc

        clip_box = {"text": ""}

        def _fake_read() -> dict:
            return {"status": "ok" if clip_box["text"] else "empty", "text": clip_box["text"]}

        def _fake_write(txt: str) -> dict:
            clip_box["text"] = txt
            return {"status": "ok"}

        with (
            patch.object(sc, "read_clipboard_text", side_effect=_fake_read),
            patch.object(sc, "write_clipboard_text", side_effect=_fake_write),
            patch.object(sc, "_CLIPBOARD_HISTORY", []),
            patch("friday.core.tools_facade._read_selected_text", return_value={"status": "empty", "text": ""}),
        ):
            # 1. Empty clipboard
            empty_res = sc.transform_clipboard_text("исправь ошибки")
            self.assertEqual(empty_res["status"], "empty")

            # 2. Local zero-LLM transforms: uppercase, layout fix, whitespace cleanup
            clip_box["text"] = "ghbdtn vbh"
            r_layout = sc.transform_clipboard_text("почини раскладку")
            self.assertEqual(r_layout["status"], "ok")
            self.assertEqual(r_layout["backend"], "local")
            self.assertEqual(clip_box["text"], "привет мир")

            sc.transform_clipboard_text("сделай заглавными буквами")
            self.assertEqual(clip_box["text"], "ПРИВЕТ МИР")

            clip_box["text"] = "  один   два \n  три  "
            sc.transform_clipboard_text("убери лишние пробелы")
            self.assertEqual(clip_box["text"], "один два три")

            # 3. Mocked LLM transform (strip wrapper quotes + prefix)
            clip_box["text"] = "привет, как ты?"
            with patch.object(sc, "groq_chat_completion", return_value={"ok": True, "model": "qwen", "content": '"Hello, how are you?"'}):
                r_tr = sc.transform_clipboard_text("переведи на английский")
            self.assertEqual(r_tr["status"], "ok")
            self.assertEqual(clip_box["text"], "Hello, how are you?")

            # 4. Undo restores previous clipboard text
            r_undo = sc.undo_clipboard()
            self.assertEqual(r_undo["status"], "ok")
            self.assertEqual(clip_box["text"], "привет, как ты?")

            # 5. Fast-router voice triggers
            clip_box["text"] = "некоторый текст"
            with patch.object(sc, "groq_chat_completion", return_value={"ok": True, "model": "qwen", "content": "Готовый текст"}):
                rep = fr.try_fast_route("пятница сделай вежливее текст в буфере")
            self.assertIsNotNone(rep)
            self.assertIn("обновила буфер", rep)

            rep_undo = fr.try_fast_route("пятница верни буфер назад")
            self.assertEqual(rep_undo, "Вернула прошлый текст в буфер.")
            self.assertEqual(clip_box["text"], "некоторый текст")

    def test_screen_region_crop_normalization_clamp_and_downscale(self) -> None:
        from friday.ui.screen_region import crop_image_region

        img = Image.new("RGB", (2400, 1200), color=(30, 140, 220))

        # Reversed & out-of-bounds box clamps safely
        jpg = crop_image_region(img, (2300, 900, 2600, 100), max_dim=1600)
        self.assertTrue(jpg.startswith(b"\xff\xd8\xff"))  # JPEG magic header

        # Oversized region downscales to <= max_dim
        big_jpg = crop_image_region(img, (0, 0, 2400, 1200), max_dim=1000)
        import io
        out_img = Image.open(io.BytesIO(big_jpg))
        self.assertLessEqual(max(out_img.size), 1000)
        self.assertEqual(out_img.size, (1000, 500))

        # Tiny selection rejected cleanly
        with self.assertRaises(ValueError):
            crop_image_region(img, (10, 10, 14, 14))

    def test_file_search_contents_recent_reveal_and_fast_routes(self) -> None:
        from friday.core import fast_router as fr
        from friday.tools import file_search as fs

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            f1 = root / "alpha_notes.md"
            f2 = root / "beta_code.py"
            f1.write_text("секретный маркер gemini neon inside\nвторая строка", encoding="utf-8")
            f2.write_text("print('friday rocks')\n", encoding="utf-8")
            os.utime(f1, (1_700_000_000, 1_700_000_000))
            os.utime(f2, (1_800_000_000, 1_800_000_000))

            grep_res = fs.search_file_contents("gemini neon", path=str(root))
            self.assertEqual(grep_res["status"], "ok")
            self.assertEqual(grep_res["count"], 1)
            self.assertEqual(grep_res["matches"][0]["name"], "alpha_notes.md")
            self.assertEqual(grep_res["matches"][0]["line"], 1)

            rec_res = fs.get_recent_files(folder=str(root), limit=5)
            self.assertEqual(rec_res["status"], "ok")
            self.assertEqual(rec_res["files"][0]["name"], "beta_code.py")

            bad_rev = fs.reveal_in_explorer(str(root / "missing_xyz.txt"))
            self.assertEqual(bad_rev["status"], "error")

            with patch.object(fr, "get_recent_files", return_value=rec_res):
                rep = fr.try_fast_route("пятница последние файлы в загрузках")
            self.assertIsNotNone(rep)
            self.assertIn("beta_code.py", rep)

    def test_web_panel_zero_flash_ssr_and_file_search_api(self) -> None:
        from friday.ui import web_panel as wp_mod

        fake_app = {
            "theme": "oled",
            "accent": "#f59e0b",
            "glass": 80,
            "glow": 40,
            "island_style": "glass",
            "island_accent": "",
            "island_opacity": 94,
            "island_scale": 100,
            "island_position": "top",
        }
        with patch.object(wp_mod, "get_ui_appearance", return_value=fake_app):
            rendered = wp_mod._render_panel_html()

        css_idx = rendered.index('<link rel="stylesheet" href="/static/css/tokens.css')
        init_idx = rendered.index("window.__INITIAL_APPEARANCE__=")
        self.assertLess(init_idx, css_idx)
        self.assertIn("#f59e0b", rendered[:css_idx])
        self.assertIn('"oled"', rendered[:css_idx])
        self.assertIn('id="cmdPaletteOverlay"', rendered)
        self.assertIn("triggerRegionCapture()", rendered)

        # Live HTTP server smoke check on ephemeral loopback port
        panel = wp_mod.WebControlPanel(host="127.0.0.1", port=18866)
        panel.start()
        try:
            with patch.object(wp_mod, "get_ui_appearance", return_value=fake_app):
                with urlopen("http://127.0.0.1:18866/", timeout=3.0) as resp:
                    html = resp.read().decode("utf-8")
                    self.assertIn("#f59e0b", html[: html.index("tokens.css")])
            with urlopen("http://127.0.0.1:18866/api/files/search?q=IDEAS&limit=3", timeout=3.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(data["ok"])
                self.assertIn("results", data)
        finally:
            panel.stop()

    def test_screen_state_all_minimized_passive_capture_and_live_context(self) -> None:
        from types import SimpleNamespace
        from friday.core import agent as ag_mod
        from friday.core import tools_facade as tf_mod
        from friday.tools import ui_inspector as ui_mod

        minimized_brave = [
            {"hwnd": 101, "title": "YouTube — Brave", "process_name": "brave.exe", "is_minimized": True, "is_active": False}
        ]

        # 1. full_screen=True never calls ensure_external_foreground() and detects minimized desktop
        fake_img = Image.new("RGB", (640, 360), (20, 20, 24))
        with (
            patch.object(ui_mod, "ensure_external_foreground", side_effect=AssertionError("must not steal/unminimize!")),
            patch("PIL.ImageGrab.grab", return_value=fake_img),
            patch.object(ui_mod.win32gui, "GetForegroundWindow", return_value=1),
            patch.object(ui_mod.win32gui, "GetClassName", return_value="Progman"),
            patch.object(ui_mod.win32gui, "GetWindowText", return_value="Program Manager"),
            patch.object(ui_mod.win32gui, "IsIconic", return_value=False),
        ):
            shot = ui_mod.capture_active_window_screenshot(full_screen=True)
        self.assertIn("свёрнуты", shot["window_title"])
        self.assertGreater(len(shot["_image_jpeg"]), 100)

        # 2. Live context marks minimized browser tabs cleanly
        with (
            patch.object(ag_mod, "list_open_windows", return_value=minimized_brave),
            patch.object(ag_mod.win32gui, "GetForegroundWindow", return_value=1),
            patch.object(ag_mod.win32gui, "GetWindowText", return_value="Program Manager"),
            patch.object(ag_mod.win32gui, "GetClassName", return_value="Progman"),
            patch.object(ag_mod, "is_bridge_connected", return_value=True),
            patch.object(ag_mod, "browser_list_tabs", return_value={"tabs": [{"id": 1, "active": True, "title": "Google", "url": "https://google.com"}]}),
            patch.object(ag_mod, "get_explorer_context", return_value={}),
            patch.object(ag_mod, "is_spicetify_connected", return_value=False),
            patch.object(ag_mod, "ayugram_status", return_value={}),
            patch.object(ag_mod, "list_installed_mcp", return_value={"servers": []}),
        ):
            ctx = ag_mod._build_live_context_snippet()
        self.assertIn("Рабочий стол (все окна свёрнуты)", ctx)
        self.assertIn("brave.exe", ctx)
        self.assertIn("свёрнуто в фоне", ctx)

        # 3. desktop_ui(action="list_windows") separates visible vs minimized
        with patch.object(tf_mod, "list_open_windows", return_value=minimized_brave):
            lw = tf_mod.desktop_ui("list_windows")
        self.assertEqual(lw["screen_state"], "desktop_all_minimized")
        self.assertEqual(lw["visible_on_screen"], [])
        self.assertEqual(len(lw["minimized"]), 1)

        # 4. _try_instant_screen_or_selection handles "а сейчас что открыто?" with full_screen=True + OS hint
        fake_client = SimpleNamespace(models=SimpleNamespace(generate_content=lambda **kw: SimpleNamespace(text="На экране рабочий стол.")))
        ag = ag_mod.FridayAgent(api_key="", persist_history=False)
        ag._client = fake_client
        cap_calls: list[bool] = []

        def _fake_shot(full_screen: bool = False) -> dict:
            cap_calls.append(full_screen)
            return {"status": "ok", "window_title": "Рабочий стол (все окна свёрнуты)", "_image_jpeg": b"jpg"}

        seen_prompts: list[str] = []

        def _fake_gen(**kw):
            seen_prompts.append(str(kw["contents"][0]))
            return SimpleNamespace(text="Сейчас на экране только рабочий стол, Brave свёрнут.")

        ag._client = SimpleNamespace(models=SimpleNamespace(generate_content=_fake_gen))
        with (
            patch.object(ag_mod, "capture_active_window_screenshot", side_effect=_fake_shot),
            patch.object(ag_mod, "list_open_windows", return_value=minimized_brave),
        ):
            ans1 = ag._try_instant_screen_or_selection("а сейчас что открыто?")
            ans2 = ag._try_instant_screen_or_selection("что у меня на экране?")

        self.assertEqual(cap_calls, [True, True])
        self.assertIn("рабочий стол", ans1.lower())
        self.assertIn("все окна свёрнуты", seen_prompts[0])
        self.assertIsNotNone(ans2)

    def test_video_pause_routes_to_browser_and_never_lies_via_spicetify(self) -> None:
        from friday.core import fast_router as fr

        # 1. Explicit video pause succeeds only when browser_video actually pauses it (even if Spicetify is on)
        fake_tabs = {
            "tabs": [
                {"id": 10, "active": False, "audible": False, "title": "Google", "url": "https://google.com"},
                {"id": 22, "active": False, "audible": True, "title": "YouTube", "url": "https://youtube.com/watch?v=1"},
            ]
        }
        with (
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(fr, "browser_list_tabs", return_value=fake_tabs),
            patch.object(fr, "browser_video", return_value={"status": "ok", "paused": True}) as m_bv,
            patch.object(fr, "is_spicetify_connected", return_value=True),
            patch.object(fr, "spicetify_control") as m_sp,
            patch.object(fr, "control_system_media") as m_sys,
        ):
            rep = fr.try_fast_route("пятница поставь видео на паузу")
        self.assertEqual(rep, "Пауза.")
        m_bv.assert_called_once_with("pause", tab_id=22)
        m_sp.assert_not_called()
        m_sys.assert_not_called()

        # 2. If browser has no active video, NEVER lie via Spicetify or VK_MEDIA_PLAY_PAUSE!
        with (
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(fr, "browser_list_tabs", return_value={"tabs": [{"id": 10, "active": True, "audible": False}]}),
            patch.object(fr, "browser_video", return_value={"status": "no_video"}),
            patch.object(fr, "is_spicetify_connected", return_value=True),
            patch.object(fr, "spicetify_control") as m_sp2,
            patch.object(fr, "control_system_media") as m_sys2,
        ):
            rep_fail = fr.try_fast_route("пятница поставь видео на паузу")
        self.assertIn("Не нашла активное видео", rep_fail)
        m_sp2.assert_not_called()
        m_sys2.assert_not_called()

    def test_web_panel_voice_state_in_feed(self) -> None:
        from friday.ui import web_panel as wp_mod

        panel = wp_mod.WebControlPanel(host="127.0.0.1", port=18867)
        panel.set_voice_state("listening", "Слушаю...")
        feed = panel.get_feed()
        self.assertEqual(feed["voice_state"], {"state": "listening", "text": "Слушаю..."})

    def test_ui_single_search_decluttered_and_explicit_save(self) -> None:
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent / "friday" / "ui" / "static"
        html = (root / "panel.html").read_text(encoding="utf-8")
        appearance_js = (root / "js" / "appearance.js").read_text(encoding="utf-8")
        state_js = (root / "js" / "state.js").read_text(encoding="utf-8")

        self.assertNotIn('id="globalSearchInput"', html)
        self.assertNotIn('class="tip"', html)
        self.assertNotIn('class="help-note"', html)
        self.assertIn('id="cmdPaletteOverlay"', html)
        self.assertIn('onclick="discardChanges()"', html)
        self.assertIn('onclick="saveSettings()"', html)

        self.assertIn("export async function saveAppearance()", appearance_js)
        self.assertIn("export function discardAppearance()", appearance_js)
        self.assertIn("export function onAppearanceDirty(", appearance_js)
        self.assertNotIn("_persistAppearance", appearance_js)

        self.assertIn("export async function discardChanges()", state_js)
        self.assertIn("export function syncHealthServicesToIndicators(", state_js)
        self.assertIn("qs.classList.toggle('done', hasAi)", state_js)
        self.assertIn("saveAppearance()", state_js)

    def test_visual_routine_builder_and_nl_generator(self) -> None:
        from pathlib import Path
        from friday.core.routines import draft_routine_from_text
        from friday.core.tools_facade import presets

        d1 = draft_routine_from_text(
            "когда скажу в доту — открой Steam и Discord, сверни браузер и скажи удачной катки"
        )
        self.assertTrue(d1["ok"])
        self.assertIn("в доту", d1["triggers"])
        self.assertEqual(d1["reply"], "Удачной катки")
        self.assertEqual(
            d1["steps"],
            [
                {"action": "open_app", "target": "steam"},
                {"action": "open_app", "target": "discord"},
                {"action": "minimize_app", "target": "brave"},
            ],
        )

        d2 = draft_routine_from_text("я спать — закрой все окна и выключи компьютер через 10 секунд")
        self.assertTrue(d2["ok"])
        self.assertIn("я спать", d2["triggers"])
        self.assertEqual(
            d2["steps"],
            [
                {"action": "close_all_apps", "target": ""},
                {"action": "power", "target": "shutdown", "delay_seconds": 10},
            ],
        )

        root = Path(__file__).resolve().parent.parent / "friday" / "ui" / "static"
        html = (root / "panel.html").read_text(encoding="utf-8")
        self.assertIn('id="routineStepsBuilder"', html)
        self.assertIn('id="routine_nl_prompt"', html)
        self.assertNotIn('id="routine_steps"', html)

        doc = presets.__doc__ or ""
        for kw in ("open_app", "close_all_apps", "power", "media"):
            self.assertIn(kw, doc)

    def test_phonetic_routine_trigger_matching(self) -> None:
        from unittest.mock import patch
        from friday.core import routines

        fake_presets = {
            "общение с гемини": {
                "triggers": ["общение с гемини"],
                "steps": [{"action": "open_url", "target": "https://gemini.google.com/"}],
                "reply": "Открываю",
            },
            "вечер": {
                "triggers": ["режим кино"],
                "steps": [],
                "reply": "",
            },
        }
        with patch.object(routines, "load_presets", return_value=fake_presets):
            self.assertEqual(routines.match_routine_by_intent("общение с гимини"), "общение с гемини")
            self.assertEqual(routines.match_routine_by_intent("давай общение с джемини"), "общение с гемини")
            self.assertEqual(routines.match_routine_by_intent("запусти сценарий общение гимини"), "общение с гемини")
            self.assertIsNone(routines.match_routine_by_intent("сегодня хороший вечер"))

    def test_fast_router_word_before_number_episode_order(self) -> None:
        from unittest.mock import patch
        from friday.core import fast_router

        calls: list[dict[str, object]] = []

        def fake_switch(**kwargs):
            calls.append(kwargs)
            return {"status": "ok"}

        def fake_series(**kwargs):
            calls.append(kwargs)
            return {"status": "ok", "title": kwargs.get("query")}

        with (
            patch.object(fast_router, "is_bridge_connected", return_value=True),
            patch.object(fast_router, "switch_active_tab_episode", side_effect=fake_switch),
            patch.object(fast_router, "run_site_media_recipe", side_effect=fake_series),
            patch.object(fast_router, "_pick_saved_media_site_url", return_value="https://example.test/"),
        ):
            r1 = fast_router.try_fast_route("включи сезон 2 серию 5")
            self.assertEqual(r1, "Включила 5 серию.")
            self.assertEqual(calls[-1]["season"], 2)
            self.assertEqual(calls[-1]["episode"], 5)

            r2 = fast_router.try_fast_route("включи пацаны сезон 3 эпизод 4")
            self.assertEqual(r2, "Включила.")
            self.assertEqual(calls[-1]["query"], "пацаны")
            self.assertEqual(calls[-1]["season"], 3)
            self.assertEqual(calls[-1]["episode"], 4)

    def test_island_fast_motion_and_web_panel_close_clients(self) -> None:
        from unittest.mock import MagicMock, patch
        from friday.ui.island import DynamicIsland
        from friday.ui import web_panel as wp_mod

        island = DynamicIsland()
        img = island.render_frame_image(
            state="speaking",
            lines=["Привет"],
            width=260,
            height=44,
            phase=0.0,
            fast_motion=True,
        )
        self.assertGreater(img.width, 0)
        self.assertGreater(img.height, 0)
        self.assertEqual(len(island._backdrop_cache), 0)

        panel = wp_mod.WebControlPanel(host="127.0.0.1", port=18869)
        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        panel._gui_procs.append(fake_proc)
        with patch("psutil.process_iter", return_value=[]):
            panel.close_desktop_clients()
        fake_proc.terminate.assert_called_once()
        self.assertEqual(panel._gui_procs, [])

    def test_panel_navigation_structure_and_tab_aliases(self) -> None:
        import re
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent / "friday" / "ui" / "static"
        html = (root / "panel.html").read_text(encoding="utf-8")
        nav_js = (root / "js" / "nav.js").read_text(encoding="utf-8")

        top_tabs = re.findall(r'<section\s+id="(tab-[^"]+)"\s+class="tab-pane', html)
        self.assertEqual(
            top_tabs,
            ["tab-live", "tab-voice", "tab-brain", "tab-telegram", "tab-apps", "tab-health"],
        )

        sub_bars = re.findall(r'<div\s+class="sub-tabs"\s+data-sub-group="([^"]+)"', html)
        self.assertEqual(sub_bars, ["voice", "brain", "tg", "apps", "health"])

        # Each sub-pane group has matching sub-tabs
        brain_subs = re.findall(r'class="sub-tab[^"]*"[^>]*data-sub-group="brain"\s+data-sub="([^"]+)"', html)
        self.assertEqual(brain_subs, ["models", "engineer", "memory", "automation"])
        apps_subs = re.findall(r'class="sub-tab[^"]*"[^>]*data-sub-group="apps"\s+data-sub="([^"]+)"', html)
        self.assertEqual(apps_subs, ["pc", "mcp", "plugins"])
        health_subs = re.findall(r'class="sub-tab[^"]*"[^>]*data-sub-group="health"\s+data-sub="([^"]+)"', html)
        self.assertEqual(health_subs, ["appearance", "services", "xray"])

        # Legacy tab aliases stay routable via _TAB_ALIASES and '.tab-pane#tab-' lookup
        for legacy in ("memory", "mcp", "plugins", "appearance"):
            self.assertIn(f"{legacy}:", nav_js)
        self.assertIn(".tab-pane#tab-", nav_js)

    def test_short_wake_word_voiceprint_and_speaker_ring_fallback(self) -> None:
        from collections import deque
        from pathlib import Path
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import patch

        import numpy as np

        from friday.voice import listener as vl_mod
        from friday.voice.listener_wake import verify_owner_voice
        from friday.voice.voiceprint import VoiceprintEngine

        class _FakeStream:
            def __init__(self) -> None:
                self.samples = np.empty(0, dtype=np.float32)

            def accept_waveform(self, sample_rate: int, waveform: np.ndarray) -> None:
                self.samples = np.asarray(waveform, dtype=np.float32)

            def input_finished(self) -> None:
                return

        class _FakeExtractor:
            def create_stream(self) -> _FakeStream:
                return _FakeStream()

            def is_ready(self, stream: _FakeStream) -> bool:
                return stream.samples.size >= 4000

            def compute(self, stream: _FakeStream) -> np.ndarray:
                zcr = float(np.mean(np.abs(np.diff(np.signbit(stream.samples).astype(np.float32)))))
                return np.array([1.0 if zcr < 0.08 else 0.0, 1.0 if zcr >= 0.08 else 0.0, 0.1], dtype=np.float32)

        def _tone(freq_hz: float, sec: float) -> bytes:
            t = np.linspace(0.0, sec, int(16000 * sec), endpoint=False)
            sig = np.clip(np.round(6000 * np.sin(2.0 * np.pi * freq_hz * t)), -32768, 32767).astype(np.int16)
            return sig.tobytes()

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            mf = tmp / "vp.onnx"
            mf.write_bytes(b"0" * 1_200_000)
            df = tmp / "vp.npz"

            eng = VoiceprintEngine(model_path=mf, data_path=df, extractor=_FakeExtractor(), use_vad=False)
            enr = eng.enroll_from_pcm(_tone(200.0, 2.0))
            self.assertTrue(enr["ok"])

            # 0.32s single wake word should verify cleanly (>= 0.26s threshold), while impostor is rejected
            ok_short, sc_short, rsn_short = eng.verify_pcm(_tone(200.0, 0.32), threshold=0.48)
            self.assertTrue(ok_short)
            self.assertEqual(rsn_short, "ok")
            self.assertGreater(sc_short, 0.90)

            bad_imp, _, rsn_imp = eng.verify_pcm(_tone(2400.0, 0.32), threshold=0.48)
            self.assertFalse(bad_imp)
            self.assertEqual(rsn_imp, "ok")

            # Too-short clip (<0.26s) still returns too_short directly
            too_s, sc_ts, rsn_ts = eng.verify_pcm(_tone(200.0, 0.10), threshold=0.48)
            self.assertFalse(too_s)
            self.assertEqual(sc_ts, 0.0)
            self.assertEqual(rsn_ts, "too_short")

            # verify_owner_voice falls back to _speaker_ring when pcm_override is too_short
            fake_listener = SimpleNamespace(
                _voiceprint=eng,
                _speaker_ring=deque([_tone(200.0, 0.50)], maxlen=22),
                _wake_recognizer=None,
                _wake_hit_streak=0,
                _emit_log=lambda _m: None,
            )
            with (
                patch.object(vl_mod, "is_voiceprint_enabled", return_value=True),
                patch.object(vl_mod, "get_voiceprint_threshold", return_value=0.48),
            ):
                self.assertTrue(verify_owner_voice(fake_listener, "gigaam_wake", pcm_override=_tone(200.0, 0.10)))

    def test_wave1_dialog_cancel_suppression_voiceprint_and_dedup(self) -> None:
        from unittest.mock import patch
        from friday.voice import listener as vl_mod
        from friday.voice.audio_utils import should_open_dialog_window
        from friday.voice.listener import VoiceListener
        from friday.voice.listener_recording import finalize_recording, trigger_cancel
        from friday.voice.listener_wake import process_idle_rest_wake

        self.assertFalse(should_open_dialog_window("что происходит", "⏹ Остановлено"))
        self.assertFalse(should_open_dialog_window("открой почту", "Ошибка чтения почты"))

        dispatched: list[bytes] = []
        vl = VoiceListener(on_utterance=dispatched.append)
        with (
            patch.object(vl_mod, "get_dialog_window_sec", return_value=10),
            patch.object(vl_mod, "get_audio_mode", return_value="headphones"),
        ):
            # 1. configure_dialog_followup suppresses even back-to-back open_dialog_window calls
            vl.configure_dialog_followup("включи музыку", "Включила.")
            self.assertFalse(vl.open_dialog_window(10))
            self.assertFalse(vl.open_dialog_window(10))

            # 2. Rapid double open_dialog_window on normal turn deduplicates without resetting streak
            vl._dialog_suppressed_until = 0.0
            vl.configure_dialog_followup("сколько времени", "Сейчас 21:00.")
            self.assertTrue(vl.open_dialog_window(10))
            vl._dialog_speech_streak = 2
            self.assertTrue(vl.open_dialog_window(10))
            self.assertEqual(vl._dialog_speech_streak, 2)

            # 3. trigger_cancel clears _busy immediately, bumps _turn_gen, and suppresses dialog for 3s
            vl._busy = True
            gen_before = vl._turn_gen
            trigger_cancel(vl)
            self.assertFalse(vl._busy)
            self.assertEqual(vl._turn_gen, gen_before + 1)
            self.assertFalse(vl.open_dialog_window(10))

        # 4. finalize_recording from dialog rejects stranger via voiceprint before calling on_utterance
        vl2 = VoiceListener(on_utterance=dispatched.append)
        vl2._recording = True
        vl2._from_dialog = True
        vl2._speech_chunks = 5
        vl2._rec_chunks = [b"\x01\x00" * 1600] * 6
        vp_calls: list[str] = []
        vl2._verify_owner_voice = lambda src, **_kw: vp_calls.append(src) or False  # type: ignore[assignment]
        finalize_recording(vl2)
        self.assertEqual(vp_calls, ["dialog_rec"])
        self.assertEqual(dispatched, [])

        # 5. process_idle_rest_wake skips _try_local_vosk_wake when gigaam_wake_ready=True
        vosk_called = [0]
        vl2._try_local_vosk_wake = lambda *_a, **_kw: vosk_called.__setitem__(0, vosk_called[0] + 1) or "none"  # type: ignore[assignment]
        vl2._dialog_until = 0.0
        process_idle_rest_wake(vl2, b"\x00" * 3200, 100.0, 10.0, 0.0, 40.0, "speakers", True)
        self.assertEqual(vosk_called[0], 0)

    def test_wave2_secret_redaction_vision_rotation_and_tab_fast_route(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        from google.genai import types

        from friday.config import DEFAULT_MODEL
        from friday.core import agent as ag_mod
        from friday.core import fast_router as fr
        from friday.core.agent_llm import generate_with_fallback
        from friday.core.agent_turn import run_turn_loop
        from friday.core.agent_vision import try_instant_screen_or_selection
        from friday.core.tool_handlers.system_controls import _handle_clipboard
        from friday.tools.clipboard_guard import redact_secrets_in_text

        fake_gem = "AIza" + "TestDummyGeminiKey1234567890"
        fake_groq = "gsk_" + "DummyGroqKey1234567890abcd"
        fake_oai = "sk-" + "DummyOpenAIKey1234567890abcd"
        sample = f"keys: {fake_gem}, {fake_groq}, {fake_oai}"
        masked, kinds = redact_secrets_in_text(sample)
        self.assertNotIn(fake_gem, masked)
        self.assertNotIn(fake_groq, masked)
        self.assertNotIn(fake_oai, masked)
        self.assertEqual(kinds, ["gemini_api_key", "groq_api_key", "api_key"])

        fake_tf = SimpleNamespace(
            read_clipboard_text=lambda: {"status": "ok", "text": fake_gem},
            clear_clipboard=lambda: {"status": "ok"},
        )
        cb_res = _handle_clipboard(fake_tf)
        self.assertNotIn(fake_gem, cb_res["text"])
        self.assertIn("redacted_secrets", cb_res)

        # try_instant_screen_or_selection uses _generate_with_fallback (key/model rotation)
        calls: list[str] = []

        class _FakeModels:
            def generate_content(self, model: str, contents=None, config=None):
                calls.append(model)
                if len(calls) == 1:
                    raise RuntimeError("403 PERMISSION_DENIED: API_KEY_INVALID")
                return SimpleNamespace(text="На экране открыт редактор.")

        fake_ag = ag_mod.FridayAgent.__new__(ag_mod.FridayAgent)
        fake_ag.model = DEFAULT_MODEL
        fake_ag.last_used_model = DEFAULT_MODEL
        fake_ag._api_keys = ["k1", "k2"]
        fake_ag._active_key_idx = 0
        fake_ag._api_key = "k1"
        fake_ag._exhausted_by_key = {0: set(), 1: set()}
        fake_ag._exhausted_models = fake_ag._exhausted_by_key[0]
        fake_ag._dead_models = set()
        fake_ag._slow_models = {}
        fake_ag._discussion_mode = False
        fake_ag._create_client = lambda _k: SimpleNamespace(models=_FakeModels())  # type: ignore[assignment]
        fake_ag._client = fake_ag._create_client("k1")

        # Direct generate_with_fallback rotates from key 0 -> key 1 on 403 invalid key
        steps: list[str] = []
        resp = generate_with_fallback(
            fake_ag,
            types.GenerateContentConfig(),
            on_step=lambda name, *_a: steps.append(name),
            contents="ping",
        )
        self.assertEqual(resp.text, "На экране открыт редактор.")
        self.assertEqual(fake_ag._active_key_idx, 1)
        self.assertIn("key_rotate", steps)

        # Screen shortcut routes through _generate_with_fallback
        fb_calls = [0]
        fake_ag._generate_with_fallback = lambda **_kw: fb_calls.__setitem__(0, fb_calls[0] + 1) or SimpleNamespace(text="Рабочий стол.")  # type: ignore[assignment]
        with (
            patch.object(ag_mod, "capture_active_window_screenshot", return_value={"_image_jpeg": b"JPEG", "window_title": "Desktop"}),
            patch.object(ag_mod, "list_open_windows", return_value=[]),
        ):
            scr_reply = try_instant_screen_or_selection(fake_ag, "что на экране")
        self.assertEqual(scr_reply, "Рабочий стол.")
        self.assertEqual(fb_calls[0], 1)

        # Fast tab switch alias for 'почту' -> Gmail/Yandex Mail
        switched: list[int] = []
        with (
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(fr, "browser_list_tabs", return_value={"tabs": [{"id": 7, "title": "Входящие — Gmail", "url": "https://mail.google.com"}]}),
            patch.object(fr, "browser_switch_tab", side_effect=lambda tid: switched.append(tid) or {"status": "switched"}),
        ):
            tab_reply = fr.try_fast_route("переключись на почту")
        self.assertEqual(tab_reply, "Переключила.")
        self.assertEqual(switched, [7])

        # run_turn_loop short-circuits standalone browser switch_tab without 2nd LLM round
        import threading

        fake_ag.history = [types.Content(role="user", parts=[types.Part.from_text(text="переключись на почту")])]
        fake_ag._cancel_event = threading.Event()
        fake_ag._lock = threading.RLock()
        fake_ag._last_tool_domain = ""
        fake_ag._last_turn_steps = []
        fake_ag._tool_map = {"browser": lambda **_kw: {"status": "switched", "tab_id": 7}}
        fake_ag.build_config = lambda: types.GenerateContentConfig()  # type: ignore[assignment]
        fake_ag._compact_history = lambda keep_recent=2: None  # type: ignore[assignment]
        fake_ag._maybe_polish_ayugram_text = lambda fn, args, ut: args  # type: ignore[assignment]
        fake_ag._record_action_note = lambda *_a: None  # type: ignore[assignment]
        llm_rounds = [0]

        def _one_llm_round(**_kw):
            llm_rounds[0] += 1
            fc = SimpleNamespace(name="browser", args={"action": "switch_tab", "query": "почта"})
            return SimpleNamespace(candidates=[SimpleNamespace(content=None)], function_calls=[fc], text="")

        fake_ag._generate_with_fallback = _one_llm_round  # type: ignore[assignment]
        with patch.object(ag_mod, "record_latency_tool"):
            turn_reply = run_turn_loop(fake_ag, on_step=None, steps_limit=5, user_text="переключись на почту")
        self.assertEqual(turn_reply, "Переключила.")
        self.assertEqual(llm_rounds[0], 1)

    def test_wave3_app_volume_video_index_folder_move_timer_and_guard(self) -> None:
        import os
        from pathlib import Path
        import tempfile
        from unittest.mock import patch


        from friday.config import get_dictation_hotkey
        from friday.core import fast_router as fr
        from friday.core import tools_facade as tf
        from friday.core.undo import undo_last_action
        from friday.tools import browser_bridge as bb
        from friday.tools.explorer_fs import fs_move
        from friday.voice.audio_utils import _synthesize_chime_wav

        # 1. Per-app relative volume fast route & system(action='volume_down', app_name=...)
        vol_calls: list[tuple[str, int]] = []
        with patch.object(
            fr,
            "adjust_app_volume",
            side_effect=lambda app, d: vol_calls.append((app, d)) or {"status": "ok", "volume_percent": 40},
        ):
            r1 = fr.try_fast_route("сделай браузер потише")
            r2 = fr.try_fast_route("прибавь звук в спотифае")
        self.assertIn("40%", r1 or "")
        self.assertIn("40%", r2 or "")
        self.assertEqual(vol_calls, [("браузер", -15), ("спотифае", 15)])

        with patch.object(tf, "adjust_app_volume", side_effect=lambda app, d: {"status": "ok", "app": app, "delta": d}):
            sys_res = tf.system(action="volume_down", app_name="brave")
        self.assertEqual(sys_res.get("status"), "ok")
        self.assertEqual(sys_res.get("delta"), -15)

        # 2. Video index fast route + scan_page fallback in browser_open_video_index
        with (
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(fr, "browser_open_video_index", return_value={"status": "ok", "index": 1, "title": "First Video"}),
        ):
            v_reply = fr.try_fast_route("открой первое видео")
        self.assertIn("№1", v_reply or "")
        self.assertIn("First Video", v_reply or "")

        opened_fb: list[str] = []
        with (
            patch.object(bb._BRIDGE, "call", return_value={"error": "Неизвестная команда"}),
            patch.object(
                bb,
                "browser_scan_page",
                return_value={
                    "elements": [
                        {"href": "https://www.youtube.com/watch?v=vid1", "text": "Vid 1"},
                        {"href": "https://www.youtube.com/watch?v=vid2", "text": "Vid 2"},
                    ]
                },
            ),
            patch.object(bb, "browser_open_url", side_effect=lambda url, **_kw: opened_fb.append(url) or {"status": "opened"}),
        ):
            fb_res = bb.browser_open_video_index(2)
        self.assertEqual(fb_res.get("status"), "ok")
        self.assertEqual(opened_fb, ["https://www.youtube.com/watch?v=vid2"])

        # 3. Bare folder open + real fs_move + undo_last_action roundtrip
        with tempfile.TemporaryDirectory() as tmp:
            src_dir = Path(tmp) / "src"
            dst_dir = Path(tmp) / "dst"
            src_dir.mkdir()
            dst_dir.mkdir()
            f = src_dir / "note.txt"
            f.write_text("hello", encoding="utf-8")

            mv = fs_move(str(f), str(dst_dir))
            self.assertEqual(mv.get("status"), "ok")
            self.assertTrue((dst_dir / "note.txt").is_file())
            self.assertFalse(f.exists())
            undo_last_action()
            self.assertTrue(f.is_file())
            self.assertFalse((dst_dir / "note.txt").exists())

            with (
                patch.object(fr, "resolve_user_path", return_value=dst_dir),
                patch.object(fr, "fs_open", return_value={"status": "ok"}) as mock_open,
            ):
                fld_reply = fr.try_fast_route("открой загрузки")
            self.assertIn("dst", fld_reply or "")
            mock_open.assert_called_once_with(str(dst_dir))

        # 4. Timer bell WAV + default Alt+Q dictation hotkey + quickstartStrip done class
        wav = _synthesize_chime_wav("timer")
        self.assertGreater(len(wav), 1000)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FRIDAY_DICTATION_HOTKEY", None)
            self.assertEqual(get_dictation_hotkey(), "alt+q")
        html_txt = Path("friday/ui/static/panel.html").read_text(encoding="utf-8")
        self.assertIn('id="quickstartStrip" class="quickstart-strip done"', html_txt)

    def test_wave3_corrupted_url_guard_youtube_topic_and_terminal_aliases(self) -> None:
        from unittest.mock import patch

        from friday.core import fast_router as fr
        from friday.core import tools_facade as tf
        from friday.tools.windows_launcher import has_corrupted_percent_encoding
        from friday.tools.windows_manager import _resolve_alias

        bad_url = "https://www.youtube.com/results?search_query=%D0%BF%D1%80%D0%B8%DBF%D1%82%D1%8C"
        ok_encoded = "https://www.youtube.com/results?search_query=%D0%BF%D1%80%D0%B8%D0%BF%D1%8F%D1%82%D1%8C"
        ok_plain = "https://www.youtube.com/results?search_query=припять"

        self.assertTrue(has_corrupted_percent_encoding(bad_url))
        self.assertFalse(has_corrupted_percent_encoding(ok_encoded))
        self.assertFalse(has_corrupted_percent_encoding(ok_plain))

        with patch.object(tf, "browser_open_url") as mock_open:
            err_res = tf.browser(action="open_url", url=bad_url)
        self.assertIn("error", err_res)
        mock_open.assert_not_called()

        opened_urls: list[str] = []
        vid_indices: list[int] = []
        with (
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(fr, "browser_open_url", side_effect=lambda url, **_kw: opened_urls.append(url) or {"status": "opened"}),
            patch.object(
                fr,
                "browser_open_video_index",
                side_effect=lambda index=1, **_kw: vid_indices.append(index) or {"status": "ok", "index": index, "title": "Припять 4K"},
            ),
        ):
            yt_reply = fr.try_fast_route("открой на youtube видео какое-нибудь про припять")
        self.assertEqual(opened_urls, [ok_encoded])
        self.assertEqual(vid_indices, [1])
        self.assertIn("припять", yt_reply or "")
        self.assertIn("Припять 4K", yt_reply or "")

        self.assertEqual(_resolve_alias("цмд").get("system_cmd"), "cmd.exe")
        self.assertEqual(_resolve_alias("павершелл").get("system_cmd"), "powershell.exe")

    def test_wave4_alloha_honesty(self) -> None:
        from unittest.mock import patch

        from friday.core import fast_router as fr
        from friday.tools import site_recipes as sr

        # Alloha/episode switching propagates 'unverified' honestly & dubbing fast routes work
        with (
            patch.object(sr, "browser_list_tabs", return_value={"tabs": [{"id": 5, "active": True, "url": "https://site.test/v", "title": "Show"}]}),
            patch.object(sr, "browser_scan_page", return_value={"url": "https://site.test/v", "iframes_count": 1, "elements_text": ""}),
            patch.object(sr, "browser_select_episode", return_value={"status": "unverified", "verified": False, "reason": "Плеер остался на 1-й серии."}),
        ):
            sw = sr.switch_active_tab_episode(episode=2)
        self.assertEqual(sw.get("status"), "unverified")
        self.assertNotEqual(sw.get("status"), "ok")

        with (
            patch.object(fr, "is_plugin_enabled", return_value=True),
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(
                fr,
                "browser_inspect_player",
                return_value={"status": "ok", "translation": "Дубляж", "available_translations": ["Дубляж", "LostFilm"]},
            ),
            patch.object(fr, "switch_active_tab_episode", return_value={"status": "ok", "translation": "LostFilm"}),
        ):
            dub_info = fr.try_fast_route("какие есть озвучки")
            dub_sw = fr.try_fast_route("переключи озвучку на lostfilm")
        self.assertIn("Дубляж", dub_info or "")
        self.assertIn("LostFilm", dub_info or "")
        self.assertIn("LostFilm", dub_sw or "")

    def test_wave4_1_hotfix_ordinals_and_series_honesty(self) -> None:
        from unittest.mock import patch

        from friday.core import fast_router as fr
        from friday.core.fast_helpers import _parse_russian_video_seek
        from friday.tools import site_recipes as sr

        # 1. Explicit dubbing switch routes to switch_active_tab_episode
        with (
            patch.object(fr, "is_plugin_enabled", return_value=True),
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(fr, "switch_active_tab_episode", return_value={"status": "ok", "translation": "LostFilm"}) as mock_dub2,
        ):
            r_dub = fr.try_fast_route("переключи озвучку на lostfilm")
        self.assertEqual(r_dub, "Переключила озвучку: LostFilm.")
        mock_dub2.assert_called_once_with(translation="lostfilm")

        # 3. Missing dubbing never falls through to empty dom_clicks ok
        with (
            patch.object(sr, "browser_list_tabs", return_value={"tabs": [{"id": 5, "active": True, "url": "https://site.test/v", "title": "Show"}]}),
            patch.object(sr, "browser_scan_page", return_value={"url": "https://site.test/v", "iframes_count": 1, "elements_text": ""}),
            patch.object(sr, "browser_select_episode", return_value={"status": "not_found"}),
        ):
            miss_dub = sr.switch_active_tab_episode(translation="несуществующая")
        self.assertNotEqual(miss_dub.get("status"), "ok")

        # 4. Ordinal minute seek parsing ('семнадцатую', 'двадцать пятую')
        self.assertEqual(_parse_russian_video_seek("перемотай на семнадцатую минуту"), ("seek", 1020))
        self.assertEqual(_parse_russian_video_seek("перемотай на двадцать пятую минуту"), ("seek", 1500))

        # 5. Series switch returning 'unverified' does NOT fall through into open_media_m and lie
        with (
            patch.object(fr, "is_plugin_enabled", return_value=True),
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(fr, "_pick_saved_media_site_url", return_value="https://v17.fanfilm4k.media/"),
            patch.object(
                fr,
                "run_site_media_recipe",
                return_value={"status": "unverified", "reason": "Плеер не подтвердил переключение (3-й сезон, 5-ю серию)."},
            ) as mock_recipe,
        ):
            ser_reply = fr.try_fast_route("включи мне сериал игра престолов третий сезон пятую серию")
        self.assertEqual(mock_recipe.call_count, 1)
        self.assertIn("не подтвердил", ser_reply or "")

        # 6. Quote-adjacent text like 'Открой мне"Игру престолов" третий сезон, четвёртую серию' extracts cleanly
        with (
            patch.object(fr, "is_plugin_enabled", return_value=True),
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(fr, "_pick_saved_media_site_url", return_value="https://v17.fanfilm4k.media/"),
            patch.object(fr, "run_site_media_recipe", return_value={"status": "ok", "video": {"found": True, "paused": False}}) as mock_q,
        ):
            q_reply = fr.try_fast_route('Открой мне"Игру престолов" третий сезон, четвёртую серию')
        self.assertEqual(q_reply, "Включила.")
        mock_q.assert_called_once()
        kw_q = mock_q.call_args.kwargs
        self.assertEqual(kw_q.get("query"), "игру престолов")
        self.assertEqual(kw_q.get("season"), 3)
        self.assertEqual(kw_q.get("episode"), 4)

    def test_gigaam_v4_streaming_onnx_mel_streamer_and_listener_wiring(self) -> None:
        import struct
        import threading
        import time
        from types import SimpleNamespace
        from unittest.mock import patch

        import numpy as np

        from friday.voice import listener_live_stt as lls
        from friday.voice.gigaam_streaming import GigaamLiveStreamer, _StreamingLogMel

        # 1. Pure-NumPy _StreamingLogMel streaming chunk-by-chunk equivalence vs full push
        t = np.arange(16000, dtype=np.float32) / 16000.0
        wave_arr = (0.25 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
        mel_full = _StreamingLogMel().push(wave_arr)
        self.assertEqual(mel_full.shape[0], 64)
        self.assertEqual(mel_full.shape[1], (16000 - 320) // 160 + 1)

        mel_inc = _StreamingLogMel()
        parts = [mel_inc.push(wave_arr[i : i + 1280]) for i in range(0, len(wave_arr), 1280)]
        joined = np.concatenate(parts, axis=1)
        self.assertEqual(joined.shape, mel_full.shape)
        self.assertTrue(np.allclose(joined, mel_full, atol=1e-5))
        tail = mel_inc.flush_tail()
        self.assertEqual(tail.shape[0], 64)
        self.assertGreaterEqual(tail.shape[1], 1)
        mel_inc.reset()
        self.assertEqual(mel_inc.flush_tail().shape, (64, 0))

        # 2. GigaamLiveStreamer interim -> silence endpointing -> final/reset + clear_utterance
        class _FakeStream:
            def __init__(self) -> None:
                self.calls = 0
                self.resets = 0
                self.flushes = 0

            def accept_pcm16(self, pcm_bytes: bytes) -> str:
                arr = np.frombuffer(pcm_bytes, dtype=np.int16)
                if np.max(np.abs(arr)) < 50:
                    return ["", "Пят", "Пятница, открой"][min(self.calls, 2)]
                self.calls += 1
                return "Пят" if self.calls == 1 else "Пятница, открой"

            def flush(self) -> str:
                self.flushes += 1
                return "Пятница, открой."

            def reset(self) -> None:
                self.resets += 1
                self.calls = 0

        fake_stream = _FakeStream()
        res_events: list[tuple[str, bool, bool]] = []
        end_events: list[str] = []
        end_evt = threading.Event()
        streamer = GigaamLiveStreamer(
            on_live_result=lambda txt, is_fin, sp_fin: res_events.append((txt, is_fin, sp_fin)),
            on_utterance_end=lambda txt: (end_events.append(txt), end_evt.set()),
            stream_factory=lambda: fake_stream,
        )
        streamer._SILENCE_ENDPOINT_SEC = 0.12
        streamer._TEXT_STABLE_SEC = 0.10
        self.assertTrue(streamer.start())
        loud_pcm = struct.pack("<1280h", *([1200] * 1280))
        quiet_pcm = b"\x00" * 2560
        streamer.send_audio(loud_pcm)
        streamer.send_audio(loud_pcm)
        streamer.send_audio(quiet_pcm)
        self.assertTrue(end_evt.wait(timeout=3.0))
        streamer.clear_utterance()
        time.sleep(0.05)
        streamer.stop()
        self.assertIn(("Пят", False, False), res_events)
        self.assertIn(("Пятница, открой", False, False), res_events)
        self.assertIn(("Пятница, открой.", True, True), res_events)
        self.assertEqual(end_events, [""])
        self.assertGreaterEqual(fake_stream.flushes, 1)
        self.assertGreaterEqual(fake_stream.resets, 1)

        # 3. ensure_live_stt_started routes stt_provider='gigaam' to GigaamLiveStreamer and stops others
        stopped: list[str] = []
        started_kw: list[list[str] | None] = []
        fake_dg = SimpleNamespace(is_connected=True, stop=lambda: stopped.append("dg"))
        fake_g = SimpleNamespace(is_connected=True, stop=lambda: stopped.append("google"))
        fake_listener = SimpleNamespace(
            wake_enabled=True,
            _training_paused=False,
            _stop_event=threading.Event(),
            _dg_live=fake_dg,
            _google_live=fake_g,
            _gigaam_live=None,
            _wake_words={"пятница"},
            _on_dg_live_result=lambda *_a: None,
            _on_dg_utterance_end=lambda *_a: None,
            on_log=None,
        )

        class _MockGigaamLive:
            def __init__(self, **_kw) -> None:
                self.is_connected = False

            def start(self, keywords=None) -> bool:
                self.is_connected = True
                started_kw.append(keywords)
                return True

            def stop(self) -> None:
                self.is_connected = False
                stopped.append("gigaam")

        import friday.voice.listener as vl_mod

        with (
            patch.object(vl_mod, "get_stt_provider", return_value="gigaam"),
            patch.object(vl_mod, "get_wake_engine", return_value="auto"),
            patch.object(vl_mod, "get_deepgram_api_key", return_value="dg_key"),
            patch.object(vl_mod, "get_voice_api_key", return_value=""),
            patch.object(lls, "is_gigaam_streaming_installed", return_value=True),
            patch.object(lls, "GigaamLiveStreamer", _MockGigaamLive),
        ):
            lls.ensure_live_stt_started(fake_listener)
        self.assertEqual(set(stopped), {"dg", "google"})
        self.assertIsNotNone(fake_listener._gigaam_live)
        self.assertTrue(fake_listener._gigaam_live.is_connected)
        self.assertEqual(started_kw, [["пятница"]])

    def test_gigaam_streaming_dedup_short_words_and_dynamic_island_smoothing(self) -> None:
        import threading
        from types import SimpleNamespace
        from unittest.mock import patch

        from friday.ui.island import DynamicIsland
        from friday.ui.overlay import FridayOverlay
        from friday.voice import listener_live_stt as lls
        from friday.voice.audio_utils import _StreamingAGC

        # 1. Punctuated short word ('Нет.') dispatches once and clears _gigaam_live
        dispatched: list[str] = []
        cleared: list[str] = []

        def _make_fake_listener(armed: bool = True) -> SimpleNamespace:
            return SimpleNamespace(
                _recording=False,
                _training_paused=False,
                _busy=False,
                _turn_gen=0,
                speaker=None,
                _is_any_task_active=lambda: False,
                _dg_lock=threading.Lock(),
                _dg_live_armed=armed,
                _dg_armed_until=9e12 if armed else 0.0,
                _dg_pending_parts=[],
                _dg_live_latest_cmd="",
                _dg_last_speech_ts=0.0,
                _dg_last_text="",
                _dg_wake_interim_streak=0,
                _dg_stream_tail=0,
                _dg_flush_timer=None,
                _dg_agc=_StreamingAGC(),
                _dialog_until=0.0,
                _last_idle_speech_ts=0.0,
                _wake_words={"пятница"},
                _dg_live=None,
                _google_live=None,
                _gigaam_live=SimpleNamespace(clear_utterance=lambda: cleared.append("gigaam")),
                _emit_status=lambda *_a: None,
                _verify_owner_voice=lambda *_a, **_kw: True,
                on_direct_text=lambda txt: dispatched.append(txt),
                _flush_pending_dg=lambda: None,
            )

        import friday.voice.listener as vl_mod

        li = _make_fake_listener(armed=True)
        li._flush_pending_dg = lambda: lls.flush_pending_dg(li)
        done1 = threading.Event()
        li.on_direct_text = lambda txt: (dispatched.append(txt), done1.set())
        with (
            patch.object(vl_mod, "restore_audio"),
            patch.object(vl_mod, "_play_chime_async"),
        ):
            lls.on_dg_live_result(li, "Нет.", True, True)
            self.assertTrue(done1.wait(timeout=2.0))
            lls.on_dg_utterance_end(li, "Нет.")
            lls.on_dg_utterance_end(li, "")
        self.assertEqual(dispatched, ["Нет."])
        self.assertGreaterEqual(len(cleared), 1)

        # 2. Non-short word ('Прикольно.') never duplicates when on_dg_utterance_end repeats text
        dispatched2: list[str] = []
        li2 = _make_fake_listener(armed=True)
        li2._flush_pending_dg = lambda: None
        with patch.object(lls, "dispatch_live_command", side_effect=lambda _l, c: dispatched2.append(c)):
            lls.on_dg_live_result(li2, "Прикольно.", True, True)
            lls.on_dg_utterance_end(li2, "Прикольно.")
        lls.cancel_dg_flush_timer(li2)
        self.assertEqual(dispatched2, ["Прикольно."])
        self.assertEqual(li2._dg_pending_parts, ["Прикольно."])

        # 3. FridayOverlay routes mic-prefixed live partials as 'listening'
        ov = FridayOverlay.__new__(FridayOverlay)
        shown: list[tuple[str, str, int]] = []
        ov.island = SimpleNamespace(
            show=lambda st, txt, auto_hide_ms=0: shown.append((st, txt, auto_hide_ms)),
            hide=lambda: None,
        )
        ov.show_voice_badge("🎙 Привет, как дела...")
        self.assertEqual(shown, [("listening", "🎙 Привет, как дела...", 20000)])

        # 4. DynamicIsland._compute_layout skips disk reads and quantizes listening width buckets
        isl = DynamicIsland()
        with patch("friday.ui.island.get_assistant_name", side_effect=AssertionError("disk read in _compute_layout!")):
            w1, _, _ = isl._compute_layout("listening", "🎙 А", 0.0)
            w2, _, _ = isl._compute_layout("listening", "🎙 АБ", 0.0)
        self.assertEqual(w1, w2)

    def test_memory_optimization_no_duplicate_gigaam_and_lazy_vosk(self) -> None:
        from friday.voice import gigaam_stt as gs_mod
        from friday.voice import listener as vl_mod
        from friday.voice import listener_live_stt as lls

        # 1. When streaming GigaAM is installed, gigaam_transcribe_wav never loads the second 307 MB offline copy
        with (
            patch.object(gs_mod, "is_gigaam_streaming_installed", return_value=True),
            patch.object(gs_mod, "gigaam_stream_transcribe_wav", return_value=None) as m_stream,
            patch.object(gs_mod, "_get_recognizer", side_effect=AssertionError("duplicate offline recognizer loaded!")),
        ):
            self.assertIsNone(gs_mod.gigaam_transcribe_wav(b"RIFF\x00\x00"))
        m_stream.assert_called_once()

        # 2. resolve_live_stt_target chooses 'gigaam' when streaming model is installed -> skips eager 174 MB Vosk load
        with (
            patch.object(vl_mod, "get_stt_provider", return_value="gigaam"),
            patch.object(vl_mod, "get_wake_engine", return_value="auto"),
            patch.object(vl_mod, "get_deepgram_api_key", return_value=""),
            patch.object(vl_mod, "get_voice_api_key", return_value=""),
            patch.object(lls, "is_gigaam_streaming_installed", return_value=True),
        ):
            self.assertEqual(lls.resolve_live_stt_target(), "gigaam")

    def test_deep_memory_optimization_lazy_imports_and_pure_vad(self) -> None:
        import subprocess
        import sys
        import numpy as np
        from friday.voice import voiceprint as vp_mod
        from friday.voice.wake_vad import NeuralWakeVad, create_silero_vad

        # 1. Pure-math Butterworth 80 Hz highpass produces finite float32 output without importing scipy
        t = np.arange(3200, dtype=np.float32) / 16000.0
        sig = (0.5 * np.sin(2.0 * np.pi * 400.0 * t) + 0.3).astype(np.float32)
        hp = vp_mod._apply_speech_highpass(sig, sr=16000)
        self.assertEqual(hp.dtype, np.float32)
        self.assertEqual(hp.shape, sig.shape)
        self.assertTrue(np.all(np.isfinite(hp)))

        # 2. NeuralWakeVad(load_wake=False) loads lightweight Silero VAD only and leaves openWakeWord unloaded
        vad = NeuralWakeVad(load_wake=False)
        self.assertTrue(vad.vad_ready)
        self.assertFalse(vad.wake_ready)
        self.assertGreaterEqual(vad.predict_vad(np.zeros(3200, dtype=np.int16).tobytes()), 0.0)
        vad.unload_wake()
        self.assertFalse(vad.wake_ready)
        self.assertIsNotNone(create_silero_vad())

        # 3. Fresh subprocess importing listener, tg_call, voiceprint & initializing VAD/highpass avoids heavy DLLs
        code = (
            "import sys, numpy as np\n"
            "import friday.voice.listener\n"
            "import friday.tools.tg_call\n"
            "import friday.voice.voiceprint as vp\n"
            "from friday.voice.wake_vad import NeuralWakeVad\n"
            "v = NeuralWakeVad(load_wake=False)\n"
            "assert v.vad_ready and not v.wake_ready\n"
            "vp._apply_speech_highpass(np.ones(1600, dtype=np.float32), 16000)\n"
            "bad = [m for m in ('vosk', 'scipy', 'openwakeword', 'pytgcalls', 'ntgcalls') if m in sys.modules]\n"
            "assert not bad, f'leaked heavy modules: {bad}'\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

    def test_wave3_ram_voiceprint_ort_gigaam_idle_and_lazy_telethon(self) -> None:
        import subprocess
        import sys
        import numpy as np
        from friday.voice import gigaam_streaming as gs
        from friday.voice.voiceprint import VoiceprintEngine, _OnnxSpeakerExtractor

        # 1. Direct _OnnxSpeakerExtractor (if model present) runs without importing sherpa_onnx
        vp = VoiceprintEngine()
        if vp.model_path.is_file():
            ext = _OnnxSpeakerExtractor(str(vp.model_path), num_threads=1)
            t = np.arange(32000, dtype=np.float32) / 16000.0
            wav = (0.3 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32)
            st = ext.create_stream()
            st.accept_waveform(sample_rate=16000, waveform=wav)
            st.input_finished()
            self.assertTrue(ext.is_ready(st))
            emb = ext.compute(st)
            self.assertEqual(emb.shape, (256,))
            self.assertTrue(np.all(np.isfinite(emb)))

        # 2. unload_gigaam_streaming_engine() clears _ENGINE cleanly
        prev_eng = gs._ENGINE
        try:
            gs._ENGINE = object()  # type: ignore[assignment]
            self.assertTrue(gs.unload_gigaam_streaming_engine())
            self.assertIsNone(gs._ENGINE)
            self.assertFalse(gs.unload_gigaam_streaming_engine())
        finally:
            gs._ENGINE = prev_eng

        # 3. Fresh subprocess confirms no telethon/sherpa_onnx/vosk/scipy/openwakeword/pytgcalls at startup
        code = (
            "import os, sys\n"
            "os.environ['FRIDAY_GIGAAM_IDLE_UNLOAD_SEC'] = '180'\n"
            "import friday\n"
            "import friday.tools.ayugram_bridge as ab\n"
            "import friday.tools.tg_call\n"
            "from friday.voice.voiceprint import VoiceprintEngine\n"
            "from friday.voice import gigaam_streaming as gs\n"
            "_ = VoiceprintEngine().status()\n"
            "_ = ab._AYUGRAM.get_status()\n"
            "st = gs.GigaamLiveStreamer(lambda *a: None, lambda *a: None)\n"
            "if gs.is_gigaam_streaming_installed():\n"
            "    assert st.start() is True\n"
            "    assert gs._ENGINE is None, 'GigaAM should load lazily on first speech!'\n"
            "    st.stop()\n"
            "bad = [m for m in ('telethon', 'sherpa_onnx', 'vosk', 'scipy', 'openwakeword', 'pytgcalls', 'ntgcalls') if m in sys.modules]\n"
            "assert not bad, f'leaked heavy modules: {bad}'\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

    def test_gigaam_stays_hot_by_default_and_dg_live_allows_short_wake_vp(self) -> None:
        import threading
        from types import SimpleNamespace
        from friday.voice import gigaam_streaming as gs
        from friday.voice.listener_live_stt import on_dg_live_result

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FRIDAY_GIGAAM_IDLE_UNLOAD_SEC", None)
            self.assertEqual(gs.get_gigaam_idle_unload_sec(), 0)

        vp_calls: list[tuple[str, bool]] = []
        li = SimpleNamespace(
            _busy=False,
            _recording=False,
            _training_paused=False,
            _dg_lock=threading.Lock(),
            _dg_live_armed=False,
            _dg_armed_until=0.0,
            _dg_pending_parts=[],
            _dg_live_latest_cmd="",
            _dg_last_text="",
            _dg_last_speech_ts=0.0,
            _dg_flush_timer=None,
            _dg_wake_interim_streak=0,
            _last_idle_speech_ts=0.0,
            _dialog_until=0.0,
            _wake_words={"пятница"},
            _is_any_task_active=lambda: False,
            speaker=None,
            _verify_owner_voice=lambda src, **kw: (vp_calls.append((src, bool(kw.get("allow_short")))) or True),
            _emit_status=lambda *_a: None,
        )
        with (
            patch("friday.voice.listener.duck_audio"),
            patch("friday.voice.listener._play_chime_async"),
            patch("friday.voice.listener.get_audio_mode", return_value="speakers"),
            patch("friday.voice.listener.has_pending_power_action", return_value=False),
            patch("friday.voice.listener.get_pending_confirmation", return_value=None),
        ):
            on_dg_live_result(li, "Пятница", True, True)
        self.assertEqual(vp_calls, [("dg_live", True)])
        self.assertTrue(li._dg_live_armed)


class TestBetaFinalPolish(unittest.TestCase):
    def test_expanded_gemini_fallback_models(self) -> None:
        from friday.config import FALLBACK_MODELS, FAST_MODELS, SMART_MODELS

        self.assertEqual(SMART_MODELS[0], "gemini-4-hydrogen")
        for m in ("gemini-3.8-flash", "gemini-3.6-flash", "gemini-4-hydrogen"):
            self.assertIn(m, FALLBACK_MODELS)
            self.assertIn(m, SMART_MODELS)
        self.assertIn("gemini-3.8-flash", FAST_MODELS)
        self.assertNotIn("gemini-2.5-flash", FALLBACK_MODELS)
        self.assertNotIn("gemini-4-carbon", FALLBACK_MODELS)
        self.assertNotIn("gemini-4-carbon", SMART_MODELS)

    def test_series_fast_route_handles_period_before_fullscreen(self) -> None:
        from friday.core import fast_router as fr

        with (
            patch.object(fr, "is_plugin_enabled", return_value=True),
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(fr, "_pick_saved_media_site_url", return_value="https://example-cinema.test/"),
            patch.object(
                fr,
                "run_site_media_recipe",
                return_value={"status": "ok", "video": {"found": True, "paused": False}},
            ) as mock_recipe,
        ):
            reply = fr.try_fast_route(
                "пятница, включи мне игру престолов, пятый сезон, шестая серия. и разверни на весь экран."
            )
        self.assertIn("Включила", reply or "")
        mock_recipe.assert_called_once()
        kw = mock_recipe.call_args.kwargs
        self.assertEqual(kw.get("query"), "игру престолов")
        self.assertEqual(kw.get("season"), 5)
        self.assertEqual(kw.get("episode"), 6)
        self.assertTrue(kw.get("fullscreen"))

    def test_telegram_proxy_parser_mtproto_and_socks(self) -> None:
        from telethon.network.connection import ConnectionTcpMTProxyRandomizedIntermediate
        import socks

        from friday import network as net

        for uri in (
            "tg://proxy?server=127.0.0.1&port=1443&secret=dd0123456789abcdef",
            "https://t.me/proxy?server=127.0.0.1&port=1443&secret=dd0123456789abcdef",
            "127.0.0.1:1443:dd0123456789abcdef",
        ):
            kw = net.build_telethon_client_proxy_kwargs(uri)
            self.assertIs(kw.get("connection"), ConnectionTcpMTProxyRandomizedIntermediate)
            self.assertEqual(kw.get("proxy"), ("127.0.0.1", 1443, "dd0123456789abcdef"))
            self.assertEqual(net.get_telegram_http_proxy(uri), "")

        kw_socks = net.build_telethon_client_proxy_kwargs(
            "tg://socks?server=127.0.0.1&port=1080&user=u&pass=p"
        )
        self.assertNotIn("connection", kw_socks)
        self.assertEqual(
            kw_socks.get("proxy"),
            {
                "proxy_type": socks.SOCKS5,
                "addr": "127.0.0.1",
                "port": 1080,
                "rdns": True,
                "username": "u",
                "password": "p",
            },
        )
        self.assertEqual(
            net.get_telegram_http_proxy("tg://socks?server=127.0.0.1&port=1080&user=u&pass=p"),
            "socks5://u:p@127.0.0.1:1080",
        )

        kw_url = net.build_telethon_client_proxy_kwargs("socks5://127.0.0.1:1080")
        self.assertEqual(kw_url["proxy"]["proxy_type"], socks.SOCKS5)
        self.assertEqual(kw_url["proxy"]["addr"], "127.0.0.1")
        self.assertEqual(kw_url["proxy"]["port"], 1080)
        self.assertEqual(net.get_telegram_http_proxy("socks5://127.0.0.1:1080"), "socks5://127.0.0.1:1080")

    def test_panel_html_contains_tg_proxy_and_network_hints(self) -> None:
        html = Path("friday/ui/static/panel.html").read_text(encoding="utf-8")
        self.assertIn('id="tg_proxy"', html)
        self.assertIn("SOCKS5-прокси с поддержкой UDP", html)
        self.assertIn("403 по IP", html)

    def test_env_upsert_concurrent_stress_never_loses_keys(self) -> None:
        import tempfile
        import threading
        import friday.config as cfg
        import friday.config.base as cfg_base

        with tempfile.TemporaryDirectory() as td:
            tmp_env = Path(td) / ".env"
            tmp_env.write_text(
                "GEMINI_API_KEY=keep_gemini\nFISH_AUDIO_API_KEY=keep_fish\nTELEGRAM_API_ID=123456\n",
                encoding="utf-8",
            )
            orig_pkg_env = cfg.ENV_PATH
            orig_base_env = cfg_base.ENV_PATH
            cfg.ENV_PATH = tmp_env
            cfg_base.ENV_PATH = tmp_env
            errors: list[BaseException] = []
            try:
                with patch.dict(os.environ, {}, clear=False):
                    def _worker(tid: int) -> None:
                        try:
                            for i in range(15):
                                cfg._upsert_env_var(f"STRESS_T{tid}_K{i}", f"v_{tid}_{i}")
                            with cfg.env_write_batch():
                                for i in range(15, 25):
                                    cfg._upsert_env_var(f"STRESS_T{tid}_K{i}", f"v_{tid}_{i}")
                        except BaseException as exc:  # pragma: no cover
                            errors.append(exc)

                    threads = [threading.Thread(target=_worker, args=(t,)) for t in range(8)]
                    for th in threads:
                        th.start()
                    for th in threads:
                        th.join(timeout=15.0)
            finally:
                cfg.ENV_PATH = orig_pkg_env
                cfg_base.ENV_PATH = orig_base_env

            self.assertEqual(errors, [])
            content = tmp_env.read_text(encoding="utf-8")
            kv = dict(line.split("=", 1) for line in content.splitlines() if "=" in line)
            self.assertEqual(kv.get("GEMINI_API_KEY"), "keep_gemini")
            self.assertEqual(kv.get("FISH_AUDIO_API_KEY"), "keep_fish")
            self.assertEqual(kv.get("TELEGRAM_API_ID"), "123456")
            for t in range(8):
                for i in range(25):
                    self.assertEqual(kv.get(f"STRESS_T{t}_K{i}"), f"v_{t}_{i}")

    def test_save_panel_settings_batches_env_and_skips_unchanged_reloads(self) -> None:
        import tempfile
        from types import SimpleNamespace
        import friday.config as cfg
        import friday.config.base as cfg_base
        from friday.ui.panel_routes import state_settings as ss

        with tempfile.TemporaryDirectory() as td:
            tmp_env = Path(td) / ".env"
            tmp_env.write_text(
                "\n".join([
                    "GEMINI_API_KEY=keep_gemini",
                    "FRIDAY_NET_MODE=smartdns",
                    "FRIDAY_SMART_DNS=auto",
                    "FRIDAY_PROXY=",
                    "FRIDAY_PROXY_BYPASS_LAN=1",
                    "FRIDAY_WAKE_ENGINE=auto",
                    "FRIDAY_WAKE_SENSITIVITY=0.5",
                    "FRIDAY_STT_PROVIDER=gigaam",
                    "FRIDAY_SPEECH_LANGUAGE=ru",
                    "FRIDAY_TTS_ENGINE=edge",
                    "FRIDAY_LLM_PROVIDER=gemini",
                    "FRIDAY_NAME=Пятница",
                ]) + "\n",
                encoding="utf-8",
            )
            orig_pkg_env = cfg.ENV_PATH
            orig_base_env = cfg_base.ENV_PATH
            cfg.ENV_PATH = tmp_env
            cfg_base.ENV_PATH = tmp_env
            agent_mock = SimpleNamespace(
                set_model=lambda *_a: None,
                set_voice_api_key=lambda *_a: None,
                reload_network=unittest.mock.MagicMock(),
            )
            speaker_mock = SimpleNamespace(
                set_enabled=lambda *_a: None,
                warm_fillers_async=lambda *_a: None,
                reload_client=unittest.mock.MagicMock(),
            )
            voice_mock = SimpleNamespace(
                set_aec_enabled=lambda *_a: None,
                set_wake_enabled=lambda *_a: None,
                restart_stream=unittest.mock.MagicMock(),
                reload_wake_words=unittest.mock.MagicMock(),
                reload_wake_engine=unittest.mock.MagicMock(),
                reload_voiceprint=unittest.mock.MagicMock(),
            )
            panel_mock = SimpleNamespace(agent=agent_mock, speaker=speaker_mock, voice=voice_mock)
            try:
                with (
                    patch.dict(os.environ, {}, clear=False),
                    patch.object(ss, "reload_all_network_clients") as m_net_reload,
                    patch.object(cfg_base, "_flush_env_updates", wraps=cfg_base._flush_env_updates) as m_flush,
                ):
                    cfg.load_config()
                    res = ss._save_panel_settings(
                        panel_mock,
                        {
                            "net_mode": "smartdns",
                            "smart_dns": "auto",
                            "proxy": "",
                            "proxy_bypass_lan": True,
                            "wake_engine": "auto",
                            "wake_sensitivity": 0.5,
                            "stt_provider": "gigaam",
                            "speech_language": "ru",
                            "tts_engine": "edge",
                            "llm_provider": "gemini",
                            "assistant_name": "Пятница2",
                            "max_steps": 40,
                        },
                    )
                self.assertEqual(res, {"ok": True})
                # All writes inside _save_panel_settings coalesced into a single atomic flush
                self.assertEqual(m_flush.call_count, 1)
                m_net_reload.assert_not_called()
                agent_mock.reload_network.assert_not_called()
                speaker_mock.reload_client.assert_not_called()
                voice_mock.restart_stream.assert_not_called()
                voice_mock.reload_wake_engine.assert_not_called()
                voice_mock.reload_voiceprint.assert_not_called()
                saved = tmp_env.read_text(encoding="utf-8")
                self.assertIn("GEMINI_API_KEY=keep_gemini", saved)
                self.assertIn("FRIDAY_NAME=Пятница2", saved)
                self.assertIn("FRIDAY_MAX_STEPS=40", saved)
            finally:
                cfg.ENV_PATH = orig_pkg_env
                cfg_base.ENV_PATH = orig_base_env

    def test_gemini_503_fails_over_immediately_with_cooldown_and_respects_cancel(self) -> None:
        import threading
        import time
        from types import SimpleNamespace
        from google.genai import types as _gtypes
        from friday.core.agent import FridayAgent

        ag = FridayAgent.__new__(FridayAgent)
        ag.model = "gemini-3.5-flash-lite"
        ag.last_used_model = ag.model
        ag._api_keys = ["key-1", "key-2"]
        ag._active_key_idx = 0
        ag._exhausted_models = set()
        ag._exhausted_by_key = {0: set(), 1: set()}
        ag._dead_models = set()
        ag._slow_models = {}
        ag._cancel_event = threading.Event()
        ag.history = [_gtypes.Content(role="user", parts=[_gtypes.Part.from_text(text="тест")])]

        calls: list[str] = []

        class _FakeModels:
            def generate_content(self, model, contents, config):
                calls.append(model)
                if model == "gemini-4-hydrogen":
                    raise RuntimeError("503 UNAVAILABLE: This model is currently experiencing high demand.")
                return SimpleNamespace(text="Готово через резервную модель")

        class _FakeClient:
            models = _FakeModels()

        ag._create_client = lambda _k: _FakeClient()  # type: ignore[method-assign]
        ag._client = _FakeClient()

        resp = ag._generate_with_fallback(
            config=_gtypes.GenerateContentConfig(temperature=0.2),
            prefer_smart=True,
        )
        self.assertEqual(resp.text, "Готово через резервную модель")
        # 503 switches immediately after 1 attempt (no redundant same-model key rotation) and puts model on cooldown
        self.assertEqual(calls, ["gemini-4-hydrogen", "gemini-3.5-flash-lite"])
        self.assertGreater(ag._slow_models.get("gemini-4-hydrogen", 0.0), time.monotonic())

        ag._cancel_event.set()
        calls.clear()
        with self.assertRaises(RuntimeError):
            ag._generate_with_fallback(
                config=_gtypes.GenerateContentConfig(temperature=0.2),
                prefer_smart=True,
            )
        self.assertEqual(calls, [])

    def test_gemini_strict_mode_does_not_hang_in_ollama_fallback(self) -> None:
        import threading
        from google.genai import types as _gtypes
        import friday.core.agent as _ag
        from friday.core.agent import FridayAgent
        from friday.core.agent_turn import ask_impl

        ag = FridayAgent.__new__(FridayAgent)
        ag.model = "gemini-3.5-flash-lite"
        ag.last_used_model = ag.model
        ag._client = object()
        ag._lock = threading.RLock()
        ag._cancel_event = threading.Event()
        ag._discussion_mode = False
        ag._last_tool_domain = ""
        ag._last_turn_steps = []
        ag._last_provider_error = None
        ag.history = []
        ag.build_config = lambda: _gtypes.GenerateContentConfig(system_instruction="test")  # type: ignore[method-assign]
        ag._select_route_tier = lambda _t: "smart"  # type: ignore[method-assign]
        ag._try_reply_suggestion_shortcut = lambda _t: None  # type: ignore[method-assign]
        ag._try_instant_screen_or_selection = lambda *_a, **_kw: None  # type: ignore[method-assign]
        ag._try_direct_knowledge_answer = lambda *_a, **_kw: None  # type: ignore[method-assign]
        ag._trim_history = lambda **_kw: None  # type: ignore[method-assign]
        ag._run_turn_loop = lambda **_kw: (_ for _ in ()).throw(RuntimeError("503 UNAVAILABLE"))  # type: ignore[method-assign]
        ag._try_groq_text_fallback = unittest.mock.MagicMock(return_value="groq")  # type: ignore[method-assign]

        with (
            patch.object(_ag, "try_fast_route", return_value=None),
            patch.object(_ag, "get_llm_provider", return_value="gemini"),
            patch.object(_ag, "is_openai_compat_configured", return_value=True),
            patch.object(_ag, "run_openai_compat_tool_loop") as m_compat,
        ):
            with self.assertRaises(RuntimeError):
                ask_impl(ag, "Создай HTML-страничку про себя")
        m_compat.assert_not_called()
        ag._try_groq_text_fallback.assert_not_called()

    def test_fast_open_video_index_accepts_mne_and_pozhaluysta(self) -> None:
        from friday.core import fast_router as fr

        with (
            patch.object(fr, "is_plugin_enabled", return_value=True),
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(
                fr,
                "browser_open_video_index",
                return_value={"status": "ok", "title": "Тестовое видео"},
            ) as mock_open,
        ):
            r1 = fr.try_fast_route("пятница, включи мне первое видео")
            r2 = fr.try_fast_route("открой пожалуйста второе видео")
        self.assertEqual(mock_open.call_count, 2)
        self.assertEqual(mock_open.call_args_list[0].kwargs.get("index"), 1)
        self.assertEqual(mock_open.call_args_list[1].kwargs.get("index"), 2)
        self.assertIn("видео №1", r1 or "")
        self.assertIn("видео №2", r2 or "")

    def test_zai_preset_no_think_and_hybrid_groq_zai_gemini_routing(self) -> None:
        import threading
        from friday.config import OPENAI_COMPAT_PRESETS, is_cloud_openai_compat_configured
        import friday.config.llm as cfg_llm
        import friday.core.agent as _ag
        from friday.core.agent import FridayAgent
        from friday.core.agent_llm import try_direct_knowledge_answer
        from friday.core.openai_compat import _prepare_no_think_request

        self.assertIn("zai", OPENAI_COMPAT_PRESETS)
        self.assertEqual(OPENAI_COMPAT_PRESETS["zai"]["base_url"], "https://api.z.ai/api/paas/v4")
        self.assertEqual(OPENAI_COMPAT_PRESETS["zai"]["model"], "glm-4.5-flash")
        self.assertNotIn("mistral", OPENAI_COMPAT_PRESETS)
        self.assertNotIn("sambanova", OPENAI_COMPAT_PRESETS)

        req_payload, extra_keys = _prepare_no_think_request(
            {"model": "glm-4.5-flash", "messages": [{"role": "user", "content": "привет"}]},
            [{"role": "user", "content": "привет"}],
            base_url="https://api.z.ai/api/paas/v4",
            model="glm-4.5-flash",
        )
        self.assertEqual(req_payload.get("thinking"), {"type": "disabled"})
        self.assertIn("thinking", extra_keys)

        with (
            patch.object(cfg_llm, "get_openai_compat_base_url", return_value="https://api.z.ai/api/paas/v4"),
            patch.object(cfg_llm, "get_openai_compat_api_key", return_value="id.secret"),
        ):
            self.assertTrue(is_cloud_openai_compat_configured())

        with (
            patch.object(cfg_llm, "get_openai_compat_base_url", return_value="http://127.0.0.1:11434/v1"),
            patch.object(cfg_llm, "get_openai_compat_api_key", return_value=""),
        ):
            self.assertFalse(is_cloud_openai_compat_configured())

        ag = FridayAgent.__new__(FridayAgent)
        ag.model = "gemini-3.5-flash-lite"
        ag.last_used_model = ag.model
        ag._client = object()
        ag._lock = threading.RLock()
        ag._cancel_event = threading.Event()
        ag._discussion_mode = False
        ag._last_tool_domain = ""
        ag.history = []
        ag._select_route_tier = lambda _t: "fast"  # type: ignore[method-assign]
        ag._is_pure_knowledge_or_chat_query = lambda _t: True  # type: ignore[method-assign]
        ag._build_direct_system_prompt = lambda want_smart=False: "sys"  # type: ignore[method-assign]
        ag._generate_with_fallback = lambda **_kw: (_ for _ in ()).throw(RuntimeError("503 UNAVAILABLE"))  # type: ignore[method-assign]
        ag._try_groq_text_fallback = lambda *_a, **_kw: None  # type: ignore[method-assign]

        with (
            patch.object(_ag, "get_llm_provider", return_value="hybrid"),
            patch.object(_ag, "is_cloud_openai_compat_configured", return_value=True),
            patch.object(_ag, "has_active_recall_cursor", return_value=False),
            patch.object(_ag, "try_openai_compat_direct_answer", return_value="Привет от Z.ai!") as m_dir,
        ):
            reply = try_direct_knowledge_answer(ag, "привет как дела?")
        m_dir.assert_called_once()
        self.assertIn("Z.ai", reply or "")

    def test_player_agent_clicks_native_fullscreen_before_request_fullscreen(self) -> None:
        js = Path("browser_extension/player_agent.js").read_text(encoding="utf-8")
        idx_btn = js.find(".ytp-fullscreen-button")
        idx_req = js.find("el.requestFullscreen()")
        self.assertGreater(idx_btn, 0)
        self.assertGreater(idx_req, idx_btn)
        self.assertIn('const order = ["button", "double_click", "key_f", "user_gesture"];', js)
        self.assertIn("const rootFallback = window !== window.top ? document.documentElement : null;", js)
        fs_branch = js[js.find('else if (action === "fullscreen")') :]
        self.assertNotIn("await target.requestFullscreen();", fs_branch)

    def test_cancel_active_turn_and_api_cancel_reset_busy_and_ignore_stale_reply(self) -> None:
        from friday.ui.panel_routes import chat_workspace
        from friday.ui.web_panel import WebControlPanel

        panel = WebControlPanel()
        cancelled_calls: list[bool] = []

        class _FakeAgent:
            def __init__(self) -> None:
                self._cancelled = False
                self.last_used_model = "zai:glm-4.5-flash"

            @property
            def is_cancelled(self) -> bool:
                return self._cancelled

            def cancel(self) -> None:
                self._cancelled = True
                cancelled_calls.append(True)

            def ask(self, text: str, on_step=None, images=None) -> str:
                # Simulate user clicking Stop mid-turn
                res = chat_workspace.handle_post(panel, "/api/chat/cancel", {})
                assert res == {"ok": True, "busy": False}
                assert not panel._chat_busy.is_set()
                assert panel.get_feed()["voice_state"]["state"] == "idle"
                return "Запоздалый ответ"

        panel.agent = _FakeAgent()
        seq = panel.begin_chat_turn()
        panel._run_web_command("проверка отмены", turn_seq=seq)
        self.assertEqual(cancelled_calls, [True])
        self.assertFalse(panel._chat_busy.is_set())
        assistant_evs = [ev for ev in panel.get_feed()["events"] if ev.get("kind") == "assistant"]
        self.assertEqual(assistant_evs, [])

    def test_universal_hybrid_routing_custom_primary_and_role(self) -> None:
        import os
        import threading
        from types import SimpleNamespace
        import friday.core.agent as _ag
        from friday.core.agent import FridayAgent
        from friday.core.agent_turn import ask_impl
        from friday.core.groq_runner import should_use_groq

        ag = FridayAgent.__new__(FridayAgent)
        ag.model = "gemini-3.5-flash-lite"
        ag.last_used_model = ag.model
        ag._client = None
        ag._lock = threading.RLock()
        ag._cancel_event = threading.Event()
        ag._discussion_mode = False
        ag._last_tool_domain = ""
        ag._last_turn_steps = []
        ag._last_provider_error = None
        ag.history = []
        ag._select_route_tier = lambda _t: "smart"  # type: ignore[method-assign]
        ag._is_pure_knowledge_or_chat_query = lambda _t: False  # type: ignore[method-assign]
        ag._try_direct_knowledge_answer = lambda *_a, **_kw: None  # type: ignore[method-assign]
        ag._try_reply_suggestion_shortcut = lambda _t: None  # type: ignore[method-assign]
        ag._try_instant_screen_or_selection = lambda *_a, **_kw: None  # type: ignore[method-assign]
        ag._build_groq_system_prompt = lambda: "sys"  # type: ignore[method-assign]
        ag._trim_history = lambda **_kw: None  # type: ignore[method-assign]
        ag._save_persisted_history = lambda: None  # type: ignore[method-assign]
        ag._archive_completed_turn = lambda *_a, **_kw: None  # type: ignore[method-assign]
        ag._maybe_extract_facts_async = lambda *_a, **_kw: None  # type: ignore[method-assign]
        ag._on_skill_learned = None
        ag.build_config = lambda: SimpleNamespace(system_instruction="sys")  # type: ignore[method-assign]

        env_patch = {
            "FRIDAY_LLM_PROVIDER": "hybrid",
            "FRIDAY_HYBRID_PRIMARY": "openai_compat",
            "FRIDAY_HYBRID_SECONDARY": "groq",
            "FRIDAY_HYBRID_ROLE": "fallback_only",
            "GROQ_API_KEY": "gsk_test",
        }
        with patch.dict(os.environ, env_patch, clear=False):
            self.assertFalse(should_use_groq(ag, "открой спотифай"))
            with (
                patch.object(_ag, "try_fast_route", return_value=None),
                patch.object(_ag, "is_openai_compat_configured", return_value=True),
                patch.object(_ag, "is_cloud_openai_compat_configured", return_value=True),
                patch.object(_ag, "run_openai_compat_tool_loop", return_value=None) as m_compat,
                patch.object(ag, "_run_groq_tool_loop", return_value="Готово через Groq!") as m_groq,
                patch.object(ag, "_should_use_groq", side_effect=lambda q: should_use_groq(ag, q)),
            ):
                reply = ask_impl(ag, "сделай сложное действие")
            m_compat.assert_called_once()
            m_groq.assert_called_once()
            self.assertIn("Groq", reply)

        with patch.dict(
            os.environ,
            {**env_patch, "FRIDAY_HYBRID_ROLE": "fast_and_fallback"},
            clear=False,
        ):
            self.assertTrue(should_use_groq(ag, "открой спотифай"))

        with patch.dict(
            os.environ,
            {**env_patch, "FRIDAY_HYBRID_SECONDARY": "none"},
            clear=False,
        ):
            with (
                patch.object(_ag, "try_fast_route", return_value=None),
                patch.object(_ag, "is_openai_compat_configured", return_value=True),
                patch.object(_ag, "is_cloud_openai_compat_configured", return_value=True),
                patch.object(_ag, "run_openai_compat_tool_loop", return_value=None),
                patch.object(ag, "_run_groq_tool_loop", return_value="Не должен вызываться") as m_groq_off,
                patch.object(ag, "_try_groq_text_fallback", return_value=None),
            ):
                reply_none = ask_impl(ag, "проверка без резерва")
            m_groq_off.assert_not_called()
            self.assertNotIn("Не должен вызываться", reply_none)

    def test_honest_key_and_model_verification_catches_bad_model_and_groq_403(self) -> None:
        from types import SimpleNamespace
        import httpx2
        from friday.core import openai_compat
        from friday.ui.panel_routes import state_settings

        fake_client = SimpleNamespace(
            get=lambda _url, **_kw: SimpleNamespace(
                status_code=200,
                content=b'{"data":[{"id":"glm-4.5-flash"}]}',
                text='{"data":[{"id":"glm-4.5-flash"}]}',
                json=lambda: {"data": [{"id": "glm-4.5-flash"}]},
            ),
            post=lambda _url, **_kw: SimpleNamespace(
                status_code=400,
                content=b'{"error":{"code":"1211","message":"Unknown Model"}}',
                text='{"error":{"code":"1211","message":"Unknown Model"}}',
                json=lambda: {"error": {"code": "1211", "message": "Unknown Model"}},
            ),
        )
        with patch.object(openai_compat, "_get_client", return_value=fake_client):
            res_bad = openai_compat.openai_compat_test_connection(
                base_url="https://api.z.ai/api/paas/v4",
                api_key="id.secret",
                model="glm-4-flash",
            )
        self.assertFalse(res_bad["ok"])
        self.assertTrue(res_bad["key_valid"])
        self.assertFalse(res_bad["model_verified"])
        self.assertIn("glm-4-flash", res_bad["error"])

        class _Groq403Client:
            def __init__(self, **_kw) -> None:
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def get(self, _url, **_kw):
                return SimpleNamespace(status_code=403, content=b"Access denied", text="Access denied")

        panel_stub = SimpleNamespace(voice=None, agent=None, speaker=None)
        with patch.object(httpx2, "Client", _Groq403Client):
            res_403 = state_settings.handle_post(
                panel_stub,
                "/api/llm/test_provider",
                {"provider": "groq", "api_key": "gsk_test", "model": "qwen/qwen3.8-27b"},
            )
        self.assertFalse(res_403["ok"])
        self.assertEqual(res_403["status_code"], 403)
        self.assertIn("403", res_403["error"])
        self.assertIn("прокси", res_403["error"].lower())

    def test_onboarding_first_run_html_class_injected_only_before_setup(self) -> None:
        from friday.ui import web_panel

        with (
            patch.object(web_panel, "is_onboarding_done", return_value=False),
            patch.object(web_panel, "get_api_keys", return_value=[]),
            patch.object(web_panel, "get_groq_api_key", return_value=""),
            patch.object(web_panel, "is_openai_compat_configured", return_value=False),
        ):
            html_first = web_panel._render_panel_html(csrf_token="tok")
        self.assertIn('<body class="ob-first-run">', html_first)

        with (
            patch.object(web_panel, "is_onboarding_done", return_value=True),
            patch.object(web_panel, "get_api_keys", return_value=[]),
            patch.object(web_panel, "get_groq_api_key", return_value=""),
            patch.object(web_panel, "is_openai_compat_configured", return_value=False),
        ):
            html_done = web_panel._render_panel_html(csrf_token="tok")
        self.assertNotIn("ob-first-run", html_done)

    def test_sanitize_media_search_query_strips_season_episode_and_quality(self) -> None:
        from friday.tools.site_recipes import _sanitize_media_search_query

        q1, s1, e1 = _sanitize_media_search_query("Игра престолов 3 сезон 4 серия 4K", season=0, episode=0)
        self.assertEqual(q1, "Игра престолов")
        self.assertEqual((s1, e1), (3, 4))

        q2, s2, e2 = _sanitize_media_search_query("Breaking Bad S02E09 1080p смотреть онлайн", season=0, episode=0)
        self.assertEqual(q2, "Breaking Bad")
        self.assertEqual((s2, e2), (2, 9))

        # Preserve caller-provided non-zero season/episode while still cleaning title
        q3, s3, e3 = _sanitize_media_search_query("Во все тяжкие 1 сезон 2 серия Full HD", season=5, episode=8)
        self.assertEqual(q3, "Во все тяжкие")
        self.assertEqual((s3, e3), (5, 8))

    def test_cancelled_turn_blocks_skill_learning_and_empty_replies(self) -> None:
        import os
        import threading
        from types import SimpleNamespace
        import friday.core.agent as _ag
        from friday.core.agent import FridayAgent
        from friday.core.agent_turn import ask_impl
        from friday.core.skill_learner import maybe_learn_skill_async, should_extract_skill

        steps = [
            {"tool": "browser", "args": {"action": "open_url"}, "result": {"status": "ok"}},
            {"tool": "browser", "args": {"action": "type"}, "result": {"status": "ok"}},
            {"tool": "browser", "args": {"action": "click"}, "result": {"status": "ok"}},
        ]
        self.assertFalse(should_extract_skill("Включи игру престолов 3 сезон 4 серия", steps, ""))

        fake_cancelled_agent = SimpleNamespace(
            is_cancelled=True,
            _cancel_event=threading.Event(),
        )
        fake_cancelled_agent._cancel_event.set()
        with patch("friday.core.skill_learner.submit_bg") as m_bg:
            maybe_learn_skill_async(fake_cancelled_agent, "Включи игру престолов 3 сезон 4 серия", steps, "Готово!")
        m_bg.assert_not_called()

        ag = FridayAgent.__new__(FridayAgent)
        ag.model = "gemini-3.5-flash-lite"
        ag.last_used_model = "compat:glm-4.5-flash"
        ag._client = None
        ag._lock = threading.RLock()
        ag._cancel_event = threading.Event()
        ag._discussion_mode = False
        ag._last_tool_domain = ""
        ag._last_turn_steps = list(steps)
        ag._last_provider_error = None
        ag.history = []
        ag._select_route_tier = lambda _t: "fast"  # type: ignore[method-assign]
        ag._is_pure_knowledge_or_chat_query = lambda _t: False  # type: ignore[method-assign]
        ag._try_direct_knowledge_answer = lambda *_a, **_kw: None  # type: ignore[method-assign]
        ag._try_reply_suggestion_shortcut = lambda _t: None  # type: ignore[method-assign]
        ag._try_instant_screen_or_selection = lambda *_a, **_kw: None  # type: ignore[method-assign]
        ag._trim_history = lambda **_kw: None  # type: ignore[method-assign]
        ag._save_persisted_history = lambda: None  # type: ignore[method-assign]
        ag._archive_completed_turn = lambda *_a, **_kw: None  # type: ignore[method-assign]
        ag._maybe_extract_facts_async = lambda *_a, **_kw: None  # type: ignore[method-assign]
        ag._on_skill_learned = None
        ag.build_config = lambda: SimpleNamespace(system_instruction="sys")  # type: ignore[method-assign]

        def _cancelled_compat(*_a, **_kw) -> str:
            ag._cancel_event.set()
            return ""

        with (
            patch.dict(os.environ, {"FRIDAY_LLM_PROVIDER": "openai_compat"}, clear=False),
            patch.object(_ag, "try_fast_route", return_value=None),
            patch.object(_ag, "is_openai_compat_configured", return_value=True),
            patch.object(_ag, "run_openai_compat_tool_loop", side_effect=_cancelled_compat),
            patch.object(_ag, "maybe_learn_skill_async") as m_learn,
        ):
            res = ask_impl(ag, "Включи игру престолов 3 сезон 4 серия")
        self.assertEqual(res, "")
        m_learn.assert_not_called()

    def test_zai_default_compat_preset_and_pool_key_preserves_hybrid_ui(self) -> None:
        import os
        import re
        from types import SimpleNamespace
        from friday.config import llm as cfg_llm
        from friday.ui.panel_routes import state_settings

        with patch.dict(
            os.environ,
            {"FRIDAY_OPENAI_COMPAT_PRESET": "", "FRIDAY_OPENAI_COMPAT_MODEL": ""},
            clear=False,
        ):
            self.assertEqual(cfg_llm.get_openai_compat_preset(), "zai")
            self.assertEqual(cfg_llm.get_openai_compat_model(), "glm-4.5-flash")

        panel_stub = SimpleNamespace(
            voice=None,
            speaker=None,
            agent=SimpleNamespace(active_key_index=0, reload_api_keys=lambda: None),
        )
        with (
            patch.object(state_settings, "add_api_key") as m_add,
            patch.object(state_settings, "get_masked_api_keys", return_value=[{"index": 0, "masked": "AIza...1234"}]),
        ):
            res = state_settings.handle_post(panel_stub, "/api/keys/add", {"key": "AIza-test-key-1234"})
        m_add.assert_called_once_with("AIza-test-key-1234")
        self.assertTrue(res["ok"])
        self.assertIn("active_key_index", res)

        brain_js = Path("friday/ui/static/js/brain.js").read_text(encoding="utf-8")
        m_fn = re.search(r"export async function addPoolKey\(\)\s*\{[\s\S]*?\n\}", brain_js)
        self.assertIsNotNone(m_fn)
        self.assertNotIn("loadState(", m_fn.group(0))

    def test_web_cancel_clears_dynamic_island_before_speaker_and_onboarding_ignores_stale_dismiss(self) -> None:
        from types import SimpleNamespace
        from friday.ui.panel_routes import chat_workspace

        call_order: list[tuple[str, object]] = []
        overlay_calls: list[tuple[str, str, int]] = []

        panel_stub = SimpleNamespace(
            _chat_busy=SimpleNamespace(clear=lambda: call_order.append(("clear_busy", True))),
            cancel_active_turn=lambda: call_order.append(("cancel_active_turn", True)),
            set_voice_state=lambda s, t="": call_order.append(("voice_state", s)),
            agent=SimpleNamespace(cancel=lambda: call_order.append(("agent_cancel", True))),
            on_task_end=lambda reply, cancelled: call_order.append(("on_task_end", cancelled)),
            speaker=SimpleNamespace(stop=lambda: call_order.append(("speaker_stop", True))),
            overlay=SimpleNamespace(
                show_island=lambda state, text, auto_hide_ms=0: overlay_calls.append((state, text, auto_hide_ms)),
                hide_island=lambda: overlay_calls.append(("hide", "", 0)),
            ),
            push_event=lambda *_a, **_kw: None,
        )
        res = chat_workspace.handle_post(panel_stub, "/api/chat/cancel", {})
        self.assertEqual(res, {"ok": True, "busy": False})

        idx_end = call_order.index(("on_task_end", True))
        idx_spk = call_order.index(("speaker_stop", True))
        self.assertLess(idx_end, idx_spk)
        self.assertEqual(len(overlay_calls), 1)
        self.assertEqual(overlay_calls[0][0], "error")
        self.assertGreater(overlay_calls[0][2], 0)

        ob_js = Path("friday/ui/static/js/onboarding.js").read_text(encoding="utf-8")
        self.assertIn("localStorage.removeItem(_OB_DISMISS_KEY)", ob_js)
        self.assertNotIn("dismissed = localStorage.getItem(_OB_DISMISS_KEY)", ob_js)

    def test_onboarding_key_test_ignores_foreign_glm_model_for_gemini_and_supports_hybrid(self) -> None:
        from types import SimpleNamespace
        import httpx2
        from friday.ui.panel_routes import state_settings

        posted_urls: list[str] = []

        class _Client:
            def __init__(self, **_kw) -> None:
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def get(self, url, **_kw):
                return SimpleNamespace(
                    status_code=200,
                    content=b'{"models":[{"name":"models/gemini-2.5-flash"}]}',
                    text='{"models":[{"name":"models/gemini-2.5-flash"}]}',
                    json=lambda: {"models": [{"name": "models/gemini-2.5-flash"}]},
                )

            def post(self, url, **_kw):
                posted_urls.append(url)
                return SimpleNamespace(status_code=404, text="not found", content=b"not found")

        panel_stub = SimpleNamespace(voice=None, agent=None, speaker=None)
        with patch.object(httpx2, "Client", _Client):
            res = state_settings.handle_post(
                panel_stub,
                "/api/onboarding/test_key",
                {"provider": "gemini", "api_key": "AIza-test", "model": "glm-4.5-flash"},
            )
        self.assertTrue(res["ok"])
        self.assertEqual(posted_urls, [])

        html = Path("friday/ui/static/panel.html").read_text(encoding="utf-8")
        self.assertIn('data-ob-prov="hybrid"', html)
        self.assertIn('id="ob_hybrid_primary"', html)
        self.assertIn('id="ob_secondary_api_key"', html)
        ob_js = Path("friday/ui/static/js/onboarding.js").read_text(encoding="utf-8")
        self.assertIn("const isCompat = targetProv === 'openai_compat';", ob_js)

    def test_groq_tool_loop_post_tool_429_returns_positive_confirmation(self) -> None:
        import threading
        from friday.core.agent import FridayAgent
        from friday.core import groq_runner as gr

        ag = FridayAgent.__new__(FridayAgent)
        ag.model = "gemini-3.5-flash-lite"
        ag.last_used_model = ""
        ag._lock = threading.RLock()
        ag._cancel_event = threading.Event()
        ag._last_turn_steps = []
        ag._last_provider_error = None
        ag.history = []
        ag._record_action_note = lambda *_a, **_kw: None  # type: ignore[method-assign]
        ag._tool_map = {
            "browser": lambda action="open_url", **_kw: {"status": "ok", "fullscreen": True},
        }

        calls = {"n": 0}

        def _fake_groq_chat(*_a, **_kw):
            calls["n"] += 1
            if calls["n"] == 1:
                return {
                    "ok": True,
                    "model": "openai/gpt-oss-120b",
                    "tool_calls": [
                        {
                            "id": "tc1",
                            "function": {
                                "name": "browser",
                                "arguments": '{"action": "play_video"}',
                            },
                        }
                    ],
                }
            return {
                "ok": False,
                "status_code": 429,
                "model": "openai/gpt-oss-120b",
                "error": "Rate limit reached",
            }

        with (
            patch.object(gr, "get_active_facade_tools", return_value=[lambda: None]),
            patch.object(gr, "groq_chat_completion", side_effect=_fake_groq_chat),
            patch("friday.core.agent.AGENT_TOOLS", []),
        ):
            reply = gr.run_groq_tool_loop(ag, "включи сериал", "sys", None, 5)
        self.assertIsNotNone(reply)
        self.assertIn("Готово", reply or "")

    def test_compat_429_rate_limit_message_and_version_0_5_0_beta(self) -> None:
        from types import SimpleNamespace
        from friday.core import openai_compat

        fake_client = SimpleNamespace(
            get=lambda _u, **_kw: SimpleNamespace(
                status_code=200,
                content=b'{"data":[{"id":"glm-4.5-flash"}]}',
                text='{"data":[{"id":"glm-4.5-flash"}]}',
                json=lambda: {"data": [{"id": "glm-4.5-flash"}]},
            ),
            post=lambda _u, **_kw: SimpleNamespace(
                status_code=429,
                content=b'{"error":{"code":"1302","message":"Rate limit reached"}}',
                text='{"error":{"code":"1302","message":"Rate limit reached"}}',
            ),
        )
        with patch.object(openai_compat, "_get_client", return_value=fake_client):
            res = openai_compat.openai_compat_test_connection(
                base_url="https://api.z.ai/api/paas/v4",
                api_key="id.secret",
                model="glm-4.5-flash",
            )
        self.assertFalse(res["ok"])
        self.assertTrue(res["key_valid"])
        self.assertTrue(res["rate_limited"])
        self.assertIn("лимит", res["error"].lower())

        iss_txt = Path("scripts/friday_setup.iss").read_text(encoding="utf-8")
        cargo_txt = Path("desktop_app/Cargo.toml").read_text(encoding="utf-8")
        pyproj_txt = Path("pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('MyAppVersion "0.5.0-beta"', iss_txt)
        self.assertIn("VersionInfoVersion=0.5.0.0", iss_txt)
        self.assertIn('version = "0.5.0-beta"', cargo_txt)
        self.assertIn('version = "0.5.0-beta"', pyproj_txt)


if __name__ == "__main__":
    unittest.main()
