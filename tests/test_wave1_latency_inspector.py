"""Unit tests for Wave 1 Batch 3: Live Latency Inspector («Рентген мозга»)."""

from __future__ import annotations

import http.client
import json
import socket
import unittest

from friday.core.agent import FridayAgent
from friday.core.event_bus import TOPIC_LATENCY_TRACE, Event, get_event_bus, subscribe
from friday.core.latency_inspector import (
    LatencyInspector,
    clear_latency_traces,
    get_latency_snapshot,
)
from friday.ui.web_panel import WebControlPanel, _build_panel_js_bundle, _render_panel_html


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class LatencyInspectorTest(unittest.TestCase):
    def setUp(self) -> None:
        clear_latency_traces()
        get_event_bus().clear()

    def tearDown(self) -> None:
        clear_latency_traces()
        get_event_bus().clear()

    def test_inspector_timeline_summary_async_tts_and_event_bus(self) -> None:
        insp = LatencyInspector(max_traces=10)
        bus_events: list[Event] = []
        unsub = subscribe(TOPIC_LATENCY_TRACE, bus_events.append)
        self.addCleanup(unsub)

        tid1 = insp.begin_turn(source="voice", query="открой spotify", vad_ms=320.0)
        insp.record_stage("stt", 85.4, label="deepgram", detail="Nova-3", turn_id=tid1)
        insp.record_stage("router", 12.1, label="fast_router", detail="zero-LLM", turn_id=tid1)
        insp.set_route("fast_path", model="local", reason="локальный fast-path (0 токенов)", turn_id=tid1)
        insp.record_tool("fast_focus_app", 45.0, ok=True, detail="spotify", turn_id=tid1)
        fin1 = insp.finish_turn(status="ok", model="local", turn_id=tid1)

        self.assertIsNotNone(fin1)
        self.assertEqual(fin1["route"], "fast_path")
        self.assertEqual(fin1["model"], "local")
        self.assertEqual(fin1["reason"], "локальный fast-path (0 токенов)")
        self.assertEqual(fin1["stage_totals_ms"]["vad"], 320.0)
        self.assertEqual(fin1["stage_totals_ms"]["stt"], 85.4)
        self.assertEqual(fin1["stage_totals_ms"]["router"], 12.1)
        self.assertEqual(fin1["stage_totals_ms"]["tool"], 45.0)
        self.assertEqual(len(bus_events), 1)

        # Async TTS attaches to latest completed trace
        insp.record_tts(140.0, engine="edge", cached=True, detail="cached")
        snap1 = insp.get_snapshot()
        self.assertEqual(snap1["traces"][0]["stage_totals_ms"]["tts"], 140.0)
        self.assertGreaterEqual(snap1["traces"][0]["total_with_tts_ms"], 140.0)

        # Second turn via LLM
        tid2 = insp.begin_turn(source="web", query="объясни почему падает тест")
        insp.record_stage("llm", 420.5, label="gemini-4-hydrogen", detail="step 1", turn_id=tid2)
        insp.set_route("gemini_tools", model="gemini-4-hydrogen", reason="обнаружен маркер сложной задачи (smart tier)", turn_id=tid2)
        insp.finish_turn(status="ok", model="gemini-4-hydrogen", turn_id=tid2)

        snap2 = insp.get_snapshot(limit=10)
        self.assertEqual(snap2["summary"]["count"], 2)
        self.assertEqual(snap2["summary"]["fast_path_pct"], 50.0)
        self.assertEqual(snap2["summary"]["last_route"], "gemini_tools")
        self.assertEqual(snap2["summary"]["last_model"], "gemini-4-hydrogen")
        self.assertIn("smart tier", snap2["summary"]["last_reason"])
        self.assertEqual(snap2["traces"][0]["id"], tid2)

    def test_agent_fast_path_records_trace_automatically(self) -> None:
        agent = FridayAgent(api_key="", persist_history=False)
        reply = agent.ask("пятница сколько времени")
        self.assertTrue(reply.strip())

        snap = get_latency_snapshot(limit=5)
        self.assertEqual(snap["summary"]["count"], 1)
        tr = snap["traces"][0]
        self.assertEqual(tr["route"], "fast_path")
        self.assertEqual(tr["model"], "local")
        self.assertIn("0 токенов", tr["reason"])
        self.assertEqual(tr["query"], "пятница сколько времени")

    def test_web_panel_diagnostics_endpoints_and_ui_integrity(self) -> None:
        agent = FridayAgent(api_key="", persist_history=False)
        agent.ask("пятница сколько времени")

        html = _render_panel_html()
        self.assertIn('id="cardLatencyXray"', html)
        self.assertIn('id="xrayTracesList"', html)
        self.assertIn("loadLatencyInspector()", html)
        self.assertIn("clearLatencyInspector()", html)

        bundle = _build_panel_js_bundle().decode("utf-8")
        self.assertIn("loadLatencyInspector", bundle)
        self.assertIn("clearLatencyInspector", bundle)
        self.assertIn("/api/diagnostics/latency", bundle)

        port = _free_port()
        panel = WebControlPanel(agent=agent, host="127.0.0.1", port=port)
        panel.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request("GET", "/api/diagnostics/latency?limit=10", headers={"Host": f"127.0.0.1:{port}"})
                resp = conn.getresponse()
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(resp.status, 200)
                self.assertTrue(body["ok"])
                self.assertEqual(body["summary"]["count"], 1)
                self.assertEqual(body["traces"][0]["route"], "fast_path")

                conn.request("POST", "/api/diagnostics/latency/clear", body=b"{}", headers={"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"})
                resp_clr = conn.getresponse()
                clr_body = json.loads(resp_clr.read().decode("utf-8"))
                self.assertEqual(resp_clr.status, 200)
                self.assertTrue(clr_body["ok"])

                conn.request("GET", "/api/diagnostics/latency?limit=10", headers={"Host": f"127.0.0.1:{port}"})
                resp2 = conn.getresponse()
                body2 = json.loads(resp2.read().decode("utf-8"))
                self.assertEqual(body2["summary"]["count"], 0)
            finally:
                conn.close()
        finally:
            panel.stop()


if __name__ == "__main__":
    unittest.main()
