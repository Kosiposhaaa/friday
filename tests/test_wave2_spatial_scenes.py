"""Unit tests for Wave 2 Batch 1: Desktop Scenes (F5/F9)."""

from __future__ import annotations

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from friday.core.event_bus import (
    TOPIC_SCENE_RESTORED,
    TOPIC_SCENE_SAVED,
    Event,
    get_event_bus,
    subscribe,
)
import friday.core.fast_router as fr
import friday.core.tools_facade as tf


class DesktopScenesTest(unittest.TestCase):
    def setUp(self) -> None:
        get_event_bus().clear()

    def test_overlay_parse_hotkey_spec_supports_f_keys_and_off(self) -> None:
        from friday.ui.overlay import MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, _parse_hotkey_spec

        self.assertEqual(_parse_hotkey_spec("alt+f5"), (MOD_ALT | MOD_NOREPEAT, 0x74))
        self.assertEqual(_parse_hotkey_spec("alt+f9"), (MOD_ALT | MOD_NOREPEAT, 0x78))
        self.assertEqual(
            _parse_hotkey_spec("ctrl+shift+f5"),
            (MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 0x74),
        )
        self.assertEqual(_parse_hotkey_spec("off"), (0, 0))

    def test_save_and_restore_scene_with_filters_geometry_and_bus(self) -> None:
        from friday.tools import desktop_scenes as ds

        saved_events: list[Event] = []
        restored_events: list[Event] = []
        u1 = subscribe(TOPIC_SCENE_SAVED, saved_events.append)
        u2 = subscribe(TOPIC_SCENE_RESTORED, restored_events.append)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                scenes_file = tmp_path / "desktop_scenes.json"
                work_dir = tmp_path / "work_project"
                work_dir.mkdir()
                ssh_dir = tmp_path / ".ssh"
                ssh_dir.mkdir()

                fake_tabs = {
                    "tabs": [
                        {"id": 1, "url": "https://github.com/friday/jora", "title": "Jora Repo", "active": True},
                        {"id": 2, "url": "https://online.sberbank.ru/CSAFront/index.do", "title": "Bank", "active": False},
                        {"id": 3, "url": "chrome://settings", "title": "Settings", "active": False},
                        {"id": 4, "url": "https://docs.python.org/3/", "title": "Python Docs", "active": False},
                    ]
                }
                fake_wins = [
                    {"hwnd": 101, "title": "Visual Studio Code", "process_name": "Code.exe", "is_minimized": False, "is_active": True},
                    {"hwnd": 102, "title": "KeePassXC", "process_name": "KeePassXC.exe", "is_minimized": False, "is_active": False},
                    {"hwnd": 103, "title": "Jora — Brave", "process_name": "brave.exe", "is_minimized": False, "is_active": False},
                    {"hwnd": 104, "title": "Explorer", "process_name": "explorer.exe", "is_minimized": False, "is_active": False},
                ]
                fake_explorer = {
                    "active_folder": str(work_dir),
                    "open_folders": [str(work_dir), str(ssh_dir)],
                }
                fake_spicetify = {
                    "title": "Time",
                    "artist": "Hans Zimmer",
                    "uri": "spotify:track:123",
                    "is_playing": True,
                    "position_ms": 42000,
                    "volume_percent": 75,
                }
                fake_recall = [{"title": "Jora PR #12", "domain": "github.com", "kind": "browser"}]

                with (
                    patch.object(Path, "home", return_value=tmp_path),
                    patch.object(ds, "is_bridge_connected", return_value=True),
                    patch.object(ds, "browser_list_tabs", return_value=fake_tabs),
                    patch.object(ds, "list_open_windows", return_value=fake_wins),
                    patch.object(ds, "_get_exe_for_hwnd", side_effect=lambda h: r"C:\Apps\Code.exe" if h == 101 else ""),
                    patch.object(ds.win32gui, "GetWindowPlacement", return_value=(0, 1, (0, 0), (0, 0), (50, 60, 1100, 820))),
                    patch.object(ds.win32gui, "GetWindowRect", return_value=(50, 60, 1100, 820)),
                    patch.object(ds, "get_explorer_context", return_value=fake_explorer),
                    patch.object(ds, "is_spicetify_connected", return_value=True),
                    patch.object(ds, "spicetify_now_playing", return_value=fake_spicetify),
                    patch.object(ds, "recent_recall", return_value=fake_recall),
                ):
                    saved = ds.save_desktop_scene(name="Работа", note="Фикс Audio", store_path=scenes_file)

                self.assertTrue(saved["ok"])
                self.assertEqual(saved["scene_id"], "работа")
                self.assertEqual(saved["counts"]["tabs"], 2)  # Bank + chrome:// filtered out
                self.assertEqual(saved["counts"]["windows"], 2)  # KeePassXC + explorer.exe skipped
                self.assertEqual(saved["counts"]["folders"], 1)  # ~/.ssh filtered out
                self.assertTrue(saved["counts"]["has_music"])
                self.assertIn("Фикс Audio", saved["context_summary"])
                self.assertEqual(len(saved_events), 1)

                # Off-screen multi-monitor coordinates clamp cleanly inside virtual desktop bounds
                cx, cy, cw, ch = ds._clamp_window_rect([2800, -400, 3900, 500], (0, 0, 1920, 1080))
                self.assertGreaterEqual(cx, 0)
                self.assertGreaterEqual(cy, 0)
                self.assertLessEqual(cx + cw, 1920)
                self.assertLessEqual(cy + ch, 1080)

                # close_extra=True requires confirm_gate approval
                with patch.object(ds, "request_confirmation", return_value={"approved": False}) as m_cg:
                    gated = ds.restore_desktop_scene(name="Работа", close_extra=True, store_path=scenes_file)
                self.assertEqual(gated.get("status"), "needs_confirmation")
                self.assertEqual(gated.get("blocked_by"), "confirm_gate")
                m_cg.assert_called_once()

                # Restore scene when only 1 tab is currently open and Code.exe needs relaunch
                opened_urls: list[str] = []
                opened_folders: list[str] = []
                switched_tabs: list[int] = []
                cur_tabs_seq = [
                    {"tabs": [{"id": 10, "url": "https://github.com/friday/jora", "active": False}]},
                    {
                        "tabs": [
                            {"id": 10, "url": "https://github.com/friday/jora", "active": False},
                            {"id": 11, "url": "https://docs.python.org/3/", "active": True},
                        ]
                    },
                ]
                wins_after_launch = [
                    {"hwnd": 201, "title": "Visual Studio Code", "process_name": "Code.exe", "is_minimized": False, "is_active": False},
                    {"hwnd": 203, "title": "Jora — Brave", "process_name": "brave.exe", "is_minimized": False, "is_active": False},
                ]

                with (
                    patch.object(ds, "is_bridge_connected", return_value=True),
                    patch.object(ds, "browser_list_tabs", side_effect=cur_tabs_seq),
                    patch.object(ds, "browser_open_url", side_effect=lambda url, **_kw: (opened_urls.append(url) or {"status": "ok"})),
                    patch.object(ds, "browser_switch_tab", side_effect=lambda tid: (switched_tabs.append(tid) or {"status": "ok"})),
                    patch.object(ds, "list_open_windows", side_effect=[[], wins_after_launch]),
                    patch.object(ds, "_launch_saved_window", return_value=True) as m_launch,
                    patch.object(ds, "_apply_window_geometry", return_value=True) as m_geom,
                    patch.object(ds, "force_focus_window", return_value=True) as m_focus,
                    patch.object(ds, "get_explorer_context", return_value={"open_folders": []}),
                    patch.object(ds, "fs_open", side_effect=lambda p: (opened_folders.append(p) or {"status": "ok"})),
                    patch.object(ds, "is_spicetify_connected", return_value=True),
                    patch.object(ds, "spicetify_play", return_value={"status": "ok"}) as m_sp_play,
                    patch.object(ds, "spicetify_control", return_value={"status": "ok"}) as m_sp_ctrl,
                ):
                    restored = ds.restore_desktop_scene(name="", store_path=scenes_file)  # "" -> quicksave fallback to newest

                self.assertTrue(restored["ok"])
                self.assertEqual(restored["scene_id"], "работа")
                self.assertEqual(opened_urls, ["https://docs.python.org/3/"])
                self.assertEqual(switched_tabs, [10])
                self.assertEqual(opened_folders, [str(work_dir)])
                m_launch.assert_called_once()
                m_geom.assert_called()
                m_focus.assert_called_once_with(201)
                m_sp_play.assert_called_once_with("Hans Zimmer Time")
                m_sp_ctrl.assert_called_once_with("seek", 42000)
                self.assertEqual(len(restored_events), 1)

                listed = ds.list_desktop_scenes(store_path=scenes_file)
                self.assertEqual(len(listed), 1)
                deleted = ds.delete_desktop_scene("Работа", store_path=scenes_file)
                self.assertTrue(deleted["ok"])
                self.assertEqual(ds.list_desktop_scenes(store_path=scenes_file), [])
        finally:
            u1()
            u2()

    def test_fast_router_facade_and_web_panel_scene_routes(self) -> None:
        from friday.ui.panel_routes import chat_workspace

        with (
            patch("friday.core.fast_router.save_desktop_scene", return_value={"ok": True, "message": "Сцена «фокус» сохранена."}) as m_s,
            patch("friday.core.fast_router.restore_desktop_scene", return_value={"ok": True, "message": "Восстановила сцену «фокус»."}) as m_r,
            patch("friday.core.fast_router.list_desktop_scenes", return_value=[{"scene_id": "фокус", "name": "фокус"}]),
            patch("friday.core.fast_router.delete_desktop_scene", return_value={"ok": True, "name": "фокус"}) as m_d,
        ):
            self.assertIn("сохранена", fr.try_fast_route("сохрани рабочий стол фокус") or "")
            m_s.assert_called_once_with(name="фокус")
            self.assertIn("фокус", fr.try_fast_route("список сцен") or "")
            self.assertIn("Восстановила", fr.try_fast_route("восстанови сцену фокус") or "")
            m_r.assert_called_once_with(name="фокус")
            self.assertIn("Удалила", fr.try_fast_route("удали сцену фокус") or "")
            m_d.assert_called_once_with("фокус")

        with (
            patch("friday.core.tools_facade.save_desktop_scene", return_value={"status": "saved", "ok": True}) as f_s,
            patch("friday.core.tools_facade.restore_desktop_scene", return_value={"status": "restored", "ok": True}) as f_r,
            patch("friday.core.tools_facade.list_desktop_scenes", return_value=[]),
        ):
            self.assertTrue(tf.system("scene_save", command="dev", content="тест")["ok"])
            f_s.assert_called_once_with(name="dev", note="тест")
            self.assertTrue(tf.system("scene_restore", command="dev")["ok"])
            f_r.assert_called_once_with(name="dev", close_extra=False)
            self.assertEqual(tf.system("scene_list")["count"], 0)

        panel_stub = SimpleNamespace()
        with (
            patch("friday.ui.panel_routes.chat_workspace.list_desktop_scenes", return_value=[{"scene_id": "quicksave"}]),
            patch("friday.ui.panel_routes.chat_workspace.save_desktop_scene", return_value={"ok": True, "status": "saved"}),
            patch("friday.ui.panel_routes.chat_workspace.restore_desktop_scene", return_value={"ok": True, "status": "restored"}),
            patch("friday.ui.panel_routes.chat_workspace.delete_desktop_scene", return_value={"ok": True, "status": "deleted"}),
        ):
            g_res = chat_workspace.handle_get(panel_stub, "/api/scenes", {})
            self.assertTrue(g_res and g_res["ok"])
            self.assertTrue(chat_workspace.handle_post(panel_stub, "/api/scenes/save", {"name": ""})["ok"])
            self.assertTrue(chat_workspace.handle_post(panel_stub, "/api/scenes/restore", {"name": "quicksave"})["ok"])
            self.assertTrue(chat_workspace.handle_post(panel_stub, "/api/scenes/delete", {"name": "quicksave"})["ok"])

        static_dir = Path(__file__).resolve().parent.parent / "friday" / "ui" / "static"
        html = (static_dir / "panel.html").read_text(encoding="utf-8")
        app_js = (static_dir / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="cardDesktopScenes"', html)
        self.assertIn('onclick="saveDesktopSceneUI()"', html)
        for fn in ("saveDesktopSceneUI", "restoreDesktopSceneUI", "deleteDesktopSceneUI"):
            self.assertIn(fn, app_js)


if __name__ == "__main__":
    unittest.main()
