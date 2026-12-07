"""Tests for desktop music bridges (Yandex CDP, YT Music Desktop, AIMP) and Apple Music."""

from __future__ import annotations

import ctypes
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock, patch

from friday.tools import desktop_music_bridges as dmb
from friday.tools import music_hub as mh


class _FakeYtmHandler(BaseHTTPRequestHandler):
    calls: list[tuple[str, str, dict]] = []

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _send_json(self, payload: dict, code: int = 200) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        _FakeYtmHandler.calls.append(("GET", self.path, {}))
        if self.path == "/api/v1/song":
            self._send_json(
                {
                    "title": "Midnight City",
                    "artist": "M83",
                    "album": "Hurry Up, We're Dreaming",
                    "isPaused": False,
                }
            )
            return
        if self.path == "/api/v1/volume":
            self._send_json({"state": 40})
            return
        self._send_json({}, code=404)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8") if length > 0 else ""
        data = json.loads(body) if body else {}
        _FakeYtmHandler.calls.append(("POST", self.path, data))
        if self.path == "/api/v1/search":
            self._send_json({"results": [{"videoId": "dQw4w9WgXcQ", "title": "Track"}]})
            return
        self._send_json({"ok": True})


class TestDesktopMusicBridges(unittest.TestCase):
    def setUp(self) -> None:
        dmb.invalidate_bridge_cache()
        _FakeYtmHandler.calls.clear()

    def test_ytm_desktop_http_server_e2e(self) -> None:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeYtmHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with patch.dict(os.environ, {"FRIDAY_YTM_DESKTOP_PORT": str(port)}):
                self.assertTrue(dmb.is_ytm_desktop_connected(use_cache=False))
                np = dmb.ytm_desktop_now_playing(use_cache=False)
                self.assertIsNotNone(np)
                assert np is not None
                self.assertEqual(np["title"], "Midnight City")
                self.assertEqual(np["artist"], "M83")
                self.assertTrue(np["is_playing"])
                self.assertEqual(np["source"], "ytm_desktop_api")

                ctrl = dmb.ytm_desktop_control("like")
                self.assertEqual(ctrl["status"], "ok")
                vol = dmb.ytm_desktop_control("volume_up")
                self.assertEqual(vol["volume"], 50)

                play_res = dmb.ytm_desktop_play("M83 Midnight City")
                self.assertEqual(play_res["status"], "ok")
                self.assertEqual(play_res["video_id"], "dQw4w9WgXcQ")
                paths = [(m, p) for m, p, _ in _FakeYtmHandler.calls]
                self.assertIn(("POST", "/api/v1/like"), paths)
                self.assertIn(("POST", "/api/v1/volume"), paths)
                self.assertIn(("POST", "/api/v1/queue"), paths)
                self.assertIn(("POST", "/api/v1/next"), paths)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_yandex_cdp_eval_control_and_launch(self) -> None:
        fake_targets = [
            {
                "id": "1",
                "type": "page",
                "url": "https://music.yandex.ru/home",
                "webSocketDebuggerUrl": "ws://127.0.0.1:9225/devtools/page/1",
            }
        ]

        class _FakeWs:
            def __init__(self, reply_val) -> None:
                self.reply_val = reply_val

            def __enter__(self):
                return self

            def __exit__(self, *args) -> None:
                return None

            def send(self, _raw: str) -> None:
                return None

            def recv(self, timeout: float = 1.0) -> str:
                return json.dumps({"id": 1, "result": {"result": {"value": self.reply_val}}})

        with (
            patch.object(dmb, "_list_yandex_cdp_targets", return_value=fake_targets),
            patch.object(dmb, "ws_connect", return_value=_FakeWs({"title": "Трек", "artist": "Кишлак", "album": "", "is_playing": True})),
        ):
            np = dmb.yandex_desktop_now_playing(use_cache=False)
            self.assertIsNotNone(np)
            assert np is not None
            self.assertEqual(np["provider"], "yandex_music")
            self.assertEqual(np["artist"], "Кишлак")
            self.assertTrue(np["is_playing"])

            already = dmb.launch_yandex_music_with_cdp()
            self.assertTrue(already["already_connected"])

        with (
            patch.object(dmb, "_list_yandex_cdp_targets", return_value=fake_targets),
            patch.object(dmb, "ws_connect", return_value=_FakeWs({"ok": True})),
        ):
            res = dmb.yandex_desktop_control("next")
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["source"], "yandex_desktop_cdp")

        with (
            patch.object(dmb, "_list_yandex_cdp_targets", return_value=[]),
            patch.object(dmb, "find_yandex_music_exe", return_value=None),
        ):
            missing = dmb.launch_yandex_music_with_cdp()
            self.assertIn("error", missing)

    def test_aimp_ipc_now_playing_and_control(self) -> None:
        fake_user32 = MagicMock()
        fake_user32.FindWindowW.side_effect = lambda cls, _t=None: 101 if cls == "AIMP2_RemoteInfo" else (202 if cls == "TAIMPMainForm" else 0)
        fake_user32.GetWindowTextLengthW.return_value = len("Daft Punk - Harder Better - AIMP")

        def _fill_text(_hwnd, buf, _size):
            buf.value = "Daft Punk - Harder Better - AIMP"
            return len(buf.value)

        fake_user32.GetWindowTextW.side_effect = _fill_text

        def _send_timeout(_hwnd, msg, wparam, _lparam, _flags, _ms, out_ptr):
            if msg == dmb.WM_AIMP_PROPERTY:
                # Set state = 2 (playing) via ctypes pointer write
                ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_size_t))[0] = 2
            return 1

        fake_user32.SendMessageTimeoutW.side_effect = _send_timeout

        with (
            patch.object(dmb.sys, "platform", "win32"),
            patch.object(dmb, "_get_user32", return_value=fake_user32),
        ):
            self.assertTrue(dmb.is_aimp_running())
            np = dmb.aimp_now_playing()
            self.assertIsNotNone(np)
            assert np is not None
            self.assertEqual(np["artist"], "Daft Punk")
            self.assertEqual(np["title"], "Harder Better")
            self.assertTrue(np["is_playing"])
            self.assertEqual(np["source"], "aimp_ipc")

            ctrl = dmb.aimp_control("next")
            self.assertEqual(ctrl["status"], "ok")
            self.assertEqual(ctrl["provider"], "aimp")

    def test_apple_music_and_hub_desktop_integration(self) -> None:
        self.assertEqual(mh.detect_provider_from_text("включи weekend в apple music"), "apple_music")
        self.assertEqual(mh.detect_provider_from_text("поставь в эпл мьюзике трек"), "apple_music")
        self.assertEqual(mh.strip_provider_phrase("Weeknd в apple music"), "Weeknd")
        self.assertEqual(mh._classify_tab_provider("https://music.apple.com/us/album/starboy"), "apple_music")
        self.assertEqual(mh._classify_tab_provider("https://vk.ru/audio?q=Miyagi"), "vk_music")

        bridge_item = {
            "title": "Самый худший день",
            "artist": "Кишлак",
            "album": "",
            "is_playing": True,
            "provider": "yandex_music",
            "provider_label": "Яндекс Музыка",
            "source": "yandex_desktop_cdp",
            "source_label": "Яндекс Музыка (Desktop)",
        }
        with (
            patch.object(mh, "is_spicetify_connected", return_value=False),
            patch.object(mh, "desktop_bridge_now_playing", return_value=[bridge_item]),
            patch.object(mh, "list_smtc_sessions", return_value=[]),
            patch.object(mh, "is_bridge_connected", return_value=False),
        ):
            np = mh.get_music_now_playing(use_cache=False)
        self.assertEqual(np["source"], "yandex_desktop_cdp")
        self.assertEqual(np["provider"], "yandex_music")
        self.assertEqual(np["display"], "Кишлак — Самый худший день")

        with (
            patch.object(mh, "get_music_priority", return_value=["yandex_music", "spotify"]),
            patch.object(mh, "is_yandex_cdp_connected", return_value=True),
            patch.object(mh, "yandex_desktop_play", return_value={"status": "ok", "source": "yandex_desktop_cdp", "provider": "yandex_music", "matched": "Кишлак"}) as m_yplay,
        ):
            res = mh.play_music("кишлак")
        m_yplay.assert_called_once_with("кишлак")
        self.assertEqual(res["source"], "yandex_desktop_cdp")

        with (
            patch.object(mh, "desktop_bridge_now_playing", return_value=[bridge_item]),
            patch.object(mh, "is_spicetify_connected", return_value=False),
            patch.object(mh, "is_yandex_cdp_connected", return_value=True),
            patch.object(mh, "yandex_desktop_control", return_value={"status": "ok", "source": "yandex_desktop_cdp", "provider": "yandex_music"}) as m_yctl,
        ):
            cres = mh.control_music("next")
        m_yctl.assert_called_once_with("next")
        self.assertEqual(cres["source"], "yandex_desktop_cdp")

    def test_web_panel_yandex_cdp_launch_route(self) -> None:
        import urllib.request
        from friday.ui.panel_routes import integrations as integ_mod
        from friday.ui.web_panel import WebControlPanel

        panel = WebControlPanel(port=0)
        panel.start()
        assert panel._server is not None
        port = panel._server.server_address[1]
        try:
            with (
                patch.object(integ_mod, "launch_yandex_music_with_cdp", return_value={"status": "ok", "port": 9225, "message": "CDP ready"}),
                patch.object(mh, "list_smtc_sessions", return_value=[]),
            ):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/music/yandex_cdp_launch",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    resp = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(resp["ok"])
                    self.assertEqual(resp["port"], 9225)
                    self.assertIn("desktop_bridges", resp["music_hub"])
        finally:
            panel.stop()
