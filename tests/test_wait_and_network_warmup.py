"""Unit tests for responsive short polling helpers and background network warmup."""

from __future__ import annotations

import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import friday.network as net
from friday.core.wait_utils import poll_until, poll_value
from friday.tools import browser_bridge as bb
from friday.tools import windows_manager as wm


class WaitAndWarmupTests(unittest.TestCase):
    def test_poll_until_returns_immediately_on_truthy_and_none_on_timeout(self) -> None:
        calls = 0

        def _pred() -> str | None:
            nonlocal calls
            calls += 1
            return "ready" if calls >= 2 else None

        res = poll_until(_pred, timeout=0.40, interval=0.01)
        self.assertEqual(res, "ready")
        self.assertEqual(calls, 2)

        t0 = time.perf_counter()
        timed_out = poll_until(lambda: False, timeout=0.04, interval=0.01)
        self.assertIsNone(timed_out)
        self.assertGreaterEqual(time.perf_counter() - t0, 0.03)

    def test_poll_value_exits_early_when_ready_and_returns_latest_on_timeout(self) -> None:
        steps = iter([1, 2, 10])
        out = poll_value(
            lambda: next(steps),
            lambda v: v >= 10,
            timeout=0.50,
            interval=0.01,
        )
        self.assertEqual(out, 10)

        fallback_val = poll_value(lambda: "partial", lambda _v: False, timeout=0.03, interval=0.01)
        self.assertEqual(fallback_val, "partial")

    def test_force_focus_window_exits_fast_without_fixed_sleep(self) -> None:
        fg_state = {"fg": 0}

        def _activate(_hwnd: int) -> None:
            fg_state["fg"] = 1234

        t0 = time.perf_counter()
        with (
            patch.object(wm.win32gui, "IsWindow", return_value=True),
            patch.object(wm.win32gui, "IsIconic", return_value=False),
            patch.object(wm.win32gui, "GetForegroundWindow", side_effect=lambda: fg_state["fg"]),
            patch.object(wm, "_activate_foreground_alt", side_effect=_activate),
        ):
            ok = wm.force_focus_window(1234)
        elapsed = time.perf_counter() - t0
        self.assertTrue(ok)
        self.assertLess(elapsed, 0.08)

    def test_browser_type_press_enter_returns_early_when_dom_updates(self) -> None:
        prev_page = {"url": "https://example.com/", "total_elements": 12}
        next_page = {"url": "https://example.com/search?q=test", "total_elements": 20}

        t0 = time.perf_counter()
        with (
            patch.object(bb, "_parse_ref", return_value=(0, 3)),
            patch.object(bb, "get_cached", return_value=prev_page),
            patch.object(bb, "_call_dom_with_frame_fallback", return_value={"status": "ok"}),
            patch.object(bb, "invalidate"),
            patch.object(bb, "browser_scan_page", return_value=next_page) as m_scan,
        ):
            res = bb.browser_type("0:3", "test", press_enter=True, scan_after=True, tab_id=1)
        elapsed = time.perf_counter() - t0

        self.assertEqual(res.get("page"), next_page)
        self.assertEqual(m_scan.call_count, 1)
        self.assertLess(elapsed, 0.55)

    def test_warm_api_connections_async_is_idempotent_and_safe(self) -> None:
        import httpx2

        done = threading.Event()
        fake_client = MagicMock()
        fake_client.__enter__.return_value = fake_client
        fake_client.head.side_effect = lambda *_a, **_kw: done.set()

        orig_started = net._WARMUP_STARTED
        try:
            net._WARMUP_STARTED = False
            with (
                patch.object(net, "apply_global_proxy", return_value="") as m_proxy,
                patch("friday.config.get_llm_provider", return_value="gemini"),
                patch.object(httpx2, "Client", return_value=fake_client),
            ):
                net.warm_api_connections_async()
                net.warm_api_connections_async()
                self.assertTrue(done.wait(timeout=2.0))
                self.assertEqual(m_proxy.call_count, 1)
                fake_client.head.assert_called_once()

            net._WARMUP_STARTED = False
            with patch.object(net, "apply_global_proxy", side_effect=RuntimeError("offline")):
                net.warm_api_connections_async()
                time.sleep(0.05)
        finally:
            net._WARMUP_STARTED = orig_started


if __name__ == "__main__":
    unittest.main()
