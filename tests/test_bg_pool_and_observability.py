"""Unit tests for shared bounded background pool and critical error observability."""

from __future__ import annotations

import threading
import unittest
from unittest.mock import patch

from friday.core import bg_pool, event_bus, prewarm


class BgPoolAndObservabilityTests(unittest.TestCase):
    def tearDown(self) -> None:
        bg_pool.reset_bg_pool()

    def test_submit_bg_runs_task_and_returns_result(self) -> None:
        bg_pool.reset_bg_pool()
        fut = bg_pool.submit_bg("ok-task", lambda a, b: a + b, 3, 4)
        self.assertIsNotNone(fut)
        self.assertEqual(fut.result(timeout=2.0), 7)

    def test_submit_bg_logs_unhandled_exceptions_instead_of_swallowing(self) -> None:
        bg_pool.reset_bg_pool()

        def _boom() -> None:
            raise RuntimeError("boom inside worker")

        with patch.object(bg_pool, "log_event") as m_log:
            fut = bg_pool.submit_bg("boom-task", _boom)
            self.assertIsNotNone(fut)
            self.assertIsNone(fut.result(timeout=2.0))

        m_log.assert_called_once()
        level, msg = m_log.call_args.args[:2]
        self.assertEqual(level, "WARN")
        self.assertIn("bg[boom-task]", msg)
        self.assertIn("boom inside worker", msg)

    def test_shutdown_bg_pool_blocks_new_tasks_and_reset_restores(self) -> None:
        bg_pool.reset_bg_pool()
        bg_pool.shutdown_bg_pool(wait=True)
        self.assertIsNone(bg_pool.submit_bg("after-shutdown", lambda: 1))

        bg_pool.reset_bg_pool()
        fut = bg_pool.submit_bg("after-reset", lambda: 42)
        self.assertIsNotNone(fut)
        self.assertEqual(fut.result(timeout=2.0), 42)

    def test_event_bus_logs_handler_exception_and_continues_delivery(self) -> None:
        delivered: list[str] = []
        done = threading.Event()

        def _bad_handler(_ev: event_bus.Event) -> None:
            raise ValueError("broken subscriber")

        def _good_handler(ev: event_bus.Event) -> None:
            delivered.append(str(ev.data.get("msg") or ""))
            done.set()

        u1 = event_bus.subscribe("test.bg_pool.obs", _bad_handler)
        u2 = event_bus.subscribe("test.bg_pool.obs", _good_handler)
        try:
            with patch.object(event_bus, "log_event") as m_log:
                event_bus.emit("test.bg_pool.obs", {"msg": "ok"})
            self.assertTrue(done.wait(timeout=1.0))
            self.assertEqual(delivered, ["ok"])
            m_log.assert_called_once()
            self.assertEqual(m_log.call_args.args[0], "WARN")
            self.assertIn("event_bus[test.bg_pool.obs]", m_log.call_args.args[1])
        finally:
            u1()
            u2()

    def test_prewarm_submits_through_bg_pool(self) -> None:
        with (
            patch.object(prewarm, "_should_warm", return_value=True),
            patch.object(prewarm, "get_cached", return_value=None),
            patch.object(prewarm, "submit_bg") as m_sub,
        ):
            prewarm.prewarm_from_partial_text("открой браузер")

        names = [c.args[0] for c in m_sub.call_args_list]
        self.assertEqual(names, ["prewarm-browser", "prewarm-windows"])


if __name__ == "__main__":
    unittest.main()
