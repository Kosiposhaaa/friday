"""Permanent regression test suite covering critical Friday behavior."""

from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path
import re
import socket
import tempfile
import time
import types
from typing import Any
import unittest
from unittest.mock import patch

import friday.core.fast_router as fr
import friday.core.tools_facade as tf
from friday.core.agent import _AWAY_SIGNATURE, FridayAgent, _TurnTruthTracker
from friday.logger import LOG_FILE, log_event, read_recent_logs
import friday.tools.ayugram_bridge as ab_mod
from friday.tools.audio_control import _match_playback_device
from friday.tools.ayugram_bridge import (
    AyuGramBridge,
    SaveDraftRequest,
    enqueue_away_message,
    is_ayugram_away_mode,
    record_away_reply,
    set_ayugram_away_mode,
    should_auto_reply_sender,
)
from friday.tools.pc_controls import convert_keyboard_layout
from friday.tools.site_recipes import (
    _find_best_link,
    _ru_search_stem_query,
    get_watch_progress,
    parse_dom_elements,
    save_active_watch_progress,
)
from friday.tools.telegram_bot import TelegramRemoteBot
from friday.tools.web_search import parse_rss_items
import friday.tools.windows_manager as wm
from friday.ui.island import DynamicIsland
from friday.ui.web_panel import _HTML_PAGE, _PANEL_HTML_PATH
from friday.voice.deepgram_stt import _build_listen_params, extract_wake_command
import friday.voice.listener as vl_mod
from friday.voice.listener import VoiceListener, should_open_dialog_window
from friday.voice.speaker import (
    INSTANT_CONFIRM_PHRASES,
    TTS_CACHE_MAX_CHARS,
    TarsSpeaker,
    _build_edge_comm_kwargs,
    _split_edge_chunks,
    _trim_leading_silence_pcm,
)


class CoreRegressionsTest(unittest.TestCase):
    def test_minimized_brave_focus_and_no_new_window(self) -> None:
        brave_hwnd, pip_hwnd, edge_hwnd = 1001, 1002, 1003
        titles = {
            brave_hwnd: "YouTube - Brave",
            pip_hwnd: "Картинка в картинке",
            edge_hwnd: "Microsoft Edge",
        }
        procs = {brave_hwnd: "brave.exe", pip_hwnd: "brave.exe", edge_hwnd: "msedge.exe"}
        fg_state = {"hwnd": 0}

        def fake_enum(cb, extra):
            for h in (pip_hwnd, brave_hwnd, edge_hwnd):
                cb(h, extra)

        with (
            patch.object(wm.win32gui, "EnumWindows", side_effect=fake_enum),
            patch.object(wm.win32gui, "IsWindow", return_value=True),
            patch.object(wm.win32gui, "IsWindowVisible", return_value=True),
            patch.object(wm.win32gui, "GetWindowText", side_effect=lambda h: titles.get(h, "")),
            patch.object(wm.win32gui, "GetWindowLong", return_value=wm.win32con.WS_EX_APPWINDOW),
            patch.object(wm.win32gui, "GetWindow", return_value=0),
            patch.object(wm, "_is_dwm_cloaked", return_value=False),
            patch.object(wm.win32gui, "IsIconic", side_effect=lambda h: h == brave_hwnd),
            patch.object(
                wm.win32gui,
                "GetWindowRect",
                side_effect=lambda h: (-32000, -32000, -31840, -31973) if h == brave_hwnd else (0, 0, 1200, 800),
            ),
            patch.object(wm.win32gui, "GetWindowPlacement", return_value=(0, 2, (0, 0), (0, 0), (0, 0, 1920, 1040))),
            patch.object(wm, "_get_process_name", side_effect=lambda h: procs.get(h, "")),
            patch.object(wm.win32gui, "GetForegroundWindow", side_effect=lambda: fg_state["hwnd"]),
            patch.object(wm.win32gui, "ShowWindow", return_value=True),
            patch.object(wm.win32gui, "BringWindowToTop", side_effect=lambda h: fg_state.__setitem__("hwnd", h)),
            patch.object(wm.win32gui, "SetForegroundWindow", side_effect=lambda h: fg_state.__setitem__("hwnd", h)),
            patch.object(wm.win32api, "keybd_event", return_value=None),
            patch.object(wm.os, "startfile", side_effect=AssertionError("os.startfile must not be called")),
        ):
            wins = wm.list_open_windows()
            self.assertTrue(any(w["hwnd"] == brave_hwnd and w["is_minimized"] for w in wins))
            matched = wm._find_matching_window("браузер", wins)
            self.assertIsNotNone(matched)
            self.assertEqual(matched["hwnd"], brave_hwnd)

            wins_edge_first = [w for w in wins if w["hwnd"] == edge_hwnd] + [w for w in wins if w["hwnd"] == brave_hwnd]
            matched_brave = wm._find_matching_window("брейв", wins_edge_first)
            self.assertIsNotNone(matched_brave)
            self.assertEqual(matched_brave["process_name"], "brave.exe")

            res = wm.focus_or_open_app("браузер")
            self.assertEqual(res.get("status"), "focused_existing")
            self.assertEqual(res.get("hwnd"), brave_hwnd)

    def test_virtual_desktop_brave_focus_without_startfile(self) -> None:
        other_hwnd = 2001
        fake_proc = types.SimpleNamespace(info={"pid": 9999, "name": "brave.exe", "exe": __file__})
        with (
            patch.object(wm, "list_open_windows", return_value=[]),
            patch.object(wm.psutil, "process_iter", return_value=[fake_proc]),
            patch.object(wm.win32gui, "EnumWindows", side_effect=lambda cb, extra: cb(other_hwnd, extra)),
            patch.object(wm.win32process, "GetWindowThreadProcessId", return_value=(1, 9999)),
            patch.object(wm.win32gui, "IsWindow", return_value=True),
            patch.object(wm.win32gui, "IsWindowVisible", return_value=True),
            patch.object(wm.win32gui, "IsIconic", return_value=False),
            patch.object(wm.win32gui, "GetWindowText", return_value="Brave - Work"),
            patch.object(wm.win32gui, "GetWindowLong", return_value=wm.win32con.WS_EX_APPWINDOW),
            patch.object(wm.win32gui, "GetWindowRect", return_value=(0, 0, 1400, 900)),
            patch.object(wm, "_get_process_name", return_value="brave.exe"),
            patch.object(wm.os.path, "isfile", return_value=True),
            patch.object(wm, "force_focus_window", return_value=True),
            patch.object(wm.os, "startfile", side_effect=AssertionError("os.startfile must not be called")),
        ):
            res = wm.focus_or_open_app("браузер")
            self.assertEqual(res.get("status"), "focused_existing")
            self.assertEqual(res.get("hwnd"), other_hwnd)

    def test_pure_knowledge_vs_pc_and_telegram_routing(self) -> None:
        for q in ("что написал сява репер", "кто такой Эйнштейн", "объясни что такое докер", "посоветуй хороший триллер"):
            self.assertTrue(FridayAgent._is_pure_knowledge_or_chat_query(q), q)
        for q in ("что написал мне Женя", "открой браузер", "что сейчас играет", "удали черновик"):
            self.assertFalse(FridayAgent._is_pure_knowledge_or_chat_query(q), q)
        self.assertFalse(_TurnTruthTracker("что написал сява репер").wants_chat_read)
        self.assertTrue(_TurnTruthTracker("что мне писал Женя в телеге").wants_chat_read)

    def test_ayugram_clear_draft_never_deletes_sent_message(self) -> None:
        with (
            patch.object(fr, "ayugram_clear_draft", return_value={"status": "draft_cleared", "recipient": "Соня"}) as m_clr,
            patch.object(fr, "ayugram_delete_message", side_effect=AssertionError("delete_message forbidden for drafts")),
        ):
            self.assertEqual(fr.try_fast_route("удали черновик"), "Удалила черновик у Соня.")
            self.assertEqual(fr.try_fast_route("удали черновик у Сони"), "Удалила черновик у Соня.")
            self.assertEqual(m_clr.call_count, 2)

        with (
            patch.object(fr, "ayugram_clear_draft", side_effect=AssertionError("clear_draft forbidden for sent msgs")),
            patch.object(fr, "ayugram_delete_message", return_value={"status": "deleted", "recipient": "Соня"}),
        ):
            self.assertEqual(fr.try_fast_route("удали последнее сообщение"), "Удалила сообщение у обоих.")

        with (
            patch.object(tf, "ayugram_clear_draft", return_value={"status": "draft_cleared"}) as m_f_clr,
            patch.object(tf, "ayugram_delete_message", side_effect=AssertionError("facade must redirect drafts")),
        ):
            self.assertEqual(tf.ayugram(action="clear_draft")["status"], "draft_cleared")
            self.assertEqual(tf.ayugram(action="draft", text="")["status"], "draft_cleared")
            self.assertEqual(tf.ayugram(action="delete", text="черновик")["status"], "draft_cleared")
            self.assertEqual(m_f_clr.call_count, 3)

        class _StubClient:
            def __init__(self) -> None:
                self.requests: list[object] = []

            async def __call__(self, req: object) -> bool:
                self.requests.append(req)
                return True

            async def delete_messages(self, *args, **kwargs):
                raise AssertionError("delete_messages must never be called")

        bridge = AyuGramBridge()
        stub = _StubClient()
        bridge._clients["main"] = stub  # type: ignore[assignment]
        bridge._last_draft = {
            "ts": time.time(),
            "account": "main",
            "entity": object(),
            "meta": {"entity_id": 777, "name": "Соня", "username": "@sonya"},
            "text": "тест",
        }
        res = asyncio.run(bridge._clear_draft_async())
        self.assertEqual(res.get("status"), "draft_cleared")
        self.assertIsNone(bridge._last_draft)
        self.assertEqual(len(stub.requests), 1)
        self.assertIsInstance(stub.requests[0], SaveDraftRequest)
        self.assertEqual(stub.requests[0].message, "")

    def test_telegram_bot_skips_offline_backlog_and_stale_messages(self) -> None:
        bot = TelegramRemoteBot()

        def fake_api_post(client, token, method, data):
            if data.get("offset") == -1:
                return {"ok": True, "result": [{"update_id": 500, "message": {"date": 1000, "text": "old"}}]}
            return {"ok": True, "result": []}

        with (
            patch.object(bot, "_api_post", side_effect=fake_api_post),
            patch.object(bot, "handle_message", side_effect=AssertionError("handle_message forbidden during flush")),
        ):
            self.assertEqual(bot._flush_pending_updates(None, "tok"), 1)
        self.assertEqual(bot._offset, 501)
        self.assertTrue(bot._backlog_flushed)

        now = 2000.0
        bot._started_at = 1995.0
        self.assertTrue(bot._is_stale_message({"date": int(now - 120)}, now_ts=now))
        self.assertTrue(bot._is_stale_message({"date": 1985}, now_ts=now))
        self.assertFalse(bot._is_stale_message({"date": int(now - 2)}, now_ts=now))
        self.assertFalse(bot._is_stale_message({"text": "no date"}, now_ts=now))

    def test_voice_guardrails_deepgram_keyterms_and_edge_chunks(self) -> None:
        params = _build_listen_params("nova-3", ["пятница"])
        kws = [v for k, v in params if k == "keyterm"]
        self.assertLessEqual(len(kws), 10)
        self.assertNotIn("Antigravity", kws)

        vl = VoiceListener(on_utterance=lambda b: None)
        vl._busy = True
        cancelled: list[bool] = []
        with patch.object(vl, "_trigger_cancel", side_effect=lambda: cancelled.append(True)):
            vl._on_dg_live_result("стоп", False, False)
            self.assertEqual(cancelled, [])
            vl._on_dg_live_result("стоп", True, False)
            self.assertEqual(cancelled, [True])

        self.assertEqual(len(_split_edge_chunks("Привет! Как твои дела? Чем займёмся сегодня?")), 1)

    def test_web_panel_static_html_integrity(self) -> None:
        self.assertTrue(_PANEL_HTML_PATH.is_file())
        self.assertIn("<!DOCTYPE html>", _HTML_PAGE)
        self.assertNotIn("Пятница уже на связи", _HTML_PAGE)
        self.assertIn('value="google_live"', _HTML_PAGE)
        self.assertIn("syncTtsEngineUI", _HTML_PAGE)
        self.assertIn('id="tts_voice"', _HTML_PAGE)
        self.assertIn('id="fishAudioBox"', _HTML_PAGE)
        self.assertIn('id="ayuVipChips"', _HTML_PAGE)
        self.assertIn('id="ayugram_away_mode"', _HTML_PAGE)
        self.assertIn('id="ayugram_away_reason"', _HTML_PAGE)
        self.assertIn('id="ayugram_away_signature"', _HTML_PAGE)
        self.assertIn('id="tab-health"', _HTML_PAGE)
        self.assertIn('id="healthServicesGrid"', _HTML_PAGE)
        self.assertIn('id="healthLogBox"', _HTML_PAGE)
        self.assertIn('id="voiceprintCard"', _HTML_PAGE)
        self.assertIn('id="voiceprint_enabled"', _HTML_PAGE)
        self.assertIn('id="voiceprint_threshold"', _HTML_PAGE)
        self.assertIn('id="vpWizardDots"', _HTML_PAGE)
        self.assertIn('id="vpLivePhrase"', _HTML_PAGE)
        self.assertIn('id="btnVpStepTrigger"', _HTML_PAGE)
        self.assertIn('id="btnVpWizardFinish"', _HTML_PAGE)
        self.assertIn('id="tgCallCard"', _HTML_PAGE)
        self.assertIn('id="badgeTgCall"', _HTML_PAGE)
        self.assertIn('id="btnStartTgCallQr"', _HTML_PAGE)
        self.assertIn('id="btnTgCallDial"', _HTML_PAGE)
        self.assertNotIn('id="btnWebRtcMic"', _HTML_PAGE)
        self.assertNotIn('id="wakeTrainBox"', _HTML_PAGE)
        html_body = _HTML_PAGE.split("<script>")[0]
        ids = re.findall(r'\bid="([^"]+)"', html_body)
        dups = [k for k, v in Counter(ids).items() if v > 1]
        self.assertEqual(dups, [])

    def test_logger_writes_and_masks_secrets(self) -> None:
        marker = f"ping_{int(time.time() * 1000)}"
        log_event("TEST", marker, api_key="secret123", elapsed_ms=12.5)
        self.assertTrue(LOG_FILE.is_file())
        tail = LOG_FILE.read_text(encoding="utf-8")[-2000:]
        self.assertIn(marker, tail)
        self.assertNotIn("secret123", tail)

    def test_ayugram_vip_matches_numeric_id_username_and_name(self) -> None:
        self.assertTrue(AyuGramBridge._match_vip("Кто-то", "", ["123456789"], sender_id=123456789))
        self.assertFalse(AyuGramBridge._match_vip("Кто-то", "", ["123456789"], sender_id=987654321))
        self.assertTrue(AyuGramBridge._match_vip("Соня", "sonechka", ["@sonechka"], sender_id=1))
        self.assertFalse(AyuGramBridge._match_vip("Соня", "other", ["@sonechka"], sender_id=1))
        self.assertTrue(AyuGramBridge._match_vip("Sonechka", "", ["Соня"], sender_id=1))
        self.assertTrue(AyuGramBridge._match_vip("Любой", "", ["*"], sender_id=42))

    def test_away_mode_fast_router_enable_disable_and_report(self) -> None:
        set_ayugram_away_mode(False)
        try:
            on_reply = fr.try_fast_route("Пятница, я отошёл")
            self.assertIsNotNone(on_reply)
            self.assertIn("автоответчика включён", on_reply)
            self.assertTrue(is_ayugram_away_mode())

            record_away_reply("Соня", "main", "Ты дома?", "Сейчас отошёл, скоро будет")
            off_reply = fr.try_fast_route("я вернулся")
            self.assertIsNotNone(off_reply)
            self.assertFalse(is_ayugram_away_mode())
            self.assertIn("Соня", off_reply)
            self.assertIn("Ты дома?", off_reply)
        finally:
            set_ayugram_away_mode(False)

    def test_generate_away_reply_appends_signature(self) -> None:
        agent = FridayAgent(api_key="", persist_history=False)
        fake_resp = types.SimpleNamespace(text="Привет! Сейчас отошёл от компа, скоро вернусь.")
        with (
            patch.object(agent, "_client", new=object()),
            patch.object(agent, "_generate_with_fallback", return_value=fake_resp),
        ):
            out = agent.generate_away_reply(
                sender_name="Соня",
                incoming_text="Ты тут?",
                recent_messages=[{"out": True, "from": "Я", "text": "Ща гляну"}],
            )
        self.assertTrue(out.endswith(_AWAY_SIGNATURE))
        self.assertIn("Пятница, ИИ-ассистент", out)
        self.assertEqual(out.count("Пятница, ИИ-ассистент"), 1)

        # Does not duplicate signature if model already included it
        fake_resp_sig = types.SimpleNamespace(text="Ок!" + _AWAY_SIGNATURE)
        with (
            patch.object(agent, "_client", new=object()),
            patch.object(agent, "_generate_with_fallback", return_value=fake_resp_sig),
        ):
            out2 = agent.generate_away_reply(sender_name="Соня", incoming_text="Ау")
        self.assertEqual(out2.count("Пятница, ИИ-ассистент"), 1)

    def test_persistent_chat_history_survives_restart_and_resets(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            hist_file = Path(tmpdir) / "chat_history.json"
            a1 = FridayAgent(api_key="", history_path=hist_file, persist_history=True)
            with patch.object(a1, "_try_direct_knowledge_answer", return_value="Меня зовут Пятница."):
                reply = a1.ask("как тебя зовут?")
            self.assertEqual(reply, "Меня зовут Пятница.")
            self.assertTrue(hist_file.is_file())

            a2 = FridayAgent(api_key="", history_path=hist_file, persist_history=True)
            texts = [p.text for c in a2.history for p in (c.parts or []) if getattr(p, "text", None)]
            self.assertIn("как тебя зовут?", texts)
            self.assertIn("Меня зовут Пятница.", texts)

            a2.reset()
            self.assertEqual(a2.history, [])
            self.assertFalse(hist_file.exists())

    def test_away_message_batching_combines_rapid_messages(self) -> None:
        flushed: list[tuple[dict[str, object], str]] = []
        set_ayugram_away_mode(True, reason="в зале")
        try:
            enqueue_away_message("main:42", "привет", {"sender": "Саня"}, lambda p, t: flushed.append((p, t)), delay_sec=0.06)
            enqueue_away_message("main:42", "ты где?", {"sender": "Саня"}, lambda p, t: flushed.append((p, t)), delay_sec=0.06)
            enqueue_away_message("main:42", "го в кс", {"sender": "Саня"}, lambda p, t: flushed.append((p, t)), delay_sec=0.06)
            time.sleep(0.18)
            self.assertEqual(len(flushed), 1)
            self.assertEqual(flushed[0][1], "привет\nты где?\nго в кс")
        finally:
            set_ayugram_away_mode(False)

    def test_away_hourly_flood_limit(self) -> None:
        set_ayugram_away_mode(True)
        try:
            self.assertTrue(should_auto_reply_sender("main:99", cooldown_sec=0.0, max_per_hour=3))
            self.assertTrue(should_auto_reply_sender("main:99", cooldown_sec=0.0, max_per_hour=3))
            self.assertTrue(should_auto_reply_sender("main:99", cooldown_sec=0.0, max_per_hour=3))
            self.assertFalse(should_auto_reply_sender("main:99", cooldown_sec=0.0, max_per_hour=3))
        finally:
            set_ayugram_away_mode(False)

    def test_read_recent_logs_and_error_filter(self) -> None:
        uniq = f"health_chk_{int(time.time() * 1000)}"
        log_event("INFO", f"{uniq}_ok")
        log_event("WARN", f"{uniq}_broken")
        all_lines = read_recent_logs(limit=40, only_errors=False)
        err_lines = read_recent_logs(limit=40, only_errors=True)
        self.assertTrue(any(f"{uniq}_ok" in ln for ln in all_lines))
        self.assertTrue(any(f"{uniq}_broken" in ln for ln in err_lines))
        self.assertFalse(any(f"{uniq}_ok" in ln for ln in err_lines))

    def test_ayugram_watchdog_reconnects_disconnected_account(self) -> None:
        class _FakeClient:
            def __init__(self) -> None:
                self.connected = False

            def is_connected(self) -> bool:
                return self.connected

            async def connect(self) -> None:
                self.connected = True

            async def is_user_authorized(self) -> bool:
                return True

            def on(self, *args, **kwargs):
                return lambda fn: fn

        bridge = AyuGramBridge()
        fake = _FakeClient()
        bridge._accounts = {"main": {"session": "main"}}
        bridge._clients = {"main": fake}  # type: ignore[dict-item]
        import friday.tools.ayugram_bridge as ab
        with (
            patch.object(ab, "get_telegram_api_id", return_value=12345),
            patch.object(ab, "get_telegram_api_hash", return_value="hash123"),
        ):
            cnt = asyncio.run(bridge._watchdog_check_once())
        self.assertEqual(cnt, 1)
        self.assertTrue(fake.connected)

    def test_rolling_summary_loads_injects_and_resets(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            hist_file = Path(tmpdir) / "chat_history.json"
            sum_file = Path(tmpdir) / "chat_summary.txt"
            sum_file.write_text("- Обсуждали тренировку и поездку в горы", encoding="utf-8")

            agent = FridayAgent(api_key="", history_path=hist_file, persist_history=True)
            self.assertIn("тренировку", agent._rolling_summary)
            cfg = agent.build_config()
            self.assertIn("поездку в горы", str(cfg.system_instruction or ""))

            # Populate 3 turns and trim to 2 -> should invoke summarizer with dropped turns
            from google.genai import types as gtypes
            agent.history = [
                gtypes.Content(role="user", parts=[gtypes.Part.from_text(text="ход 1")]),
                gtypes.Content(role="model", parts=[gtypes.Part.from_text(text="ответ 1")]),
                gtypes.Content(role="user", parts=[gtypes.Part.from_text(text="ход 2")]),
                gtypes.Content(role="model", parts=[gtypes.Part.from_text(text="ответ 2")]),
                gtypes.Content(role="user", parts=[gtypes.Part.from_text(text="ход 3")]),
                gtypes.Content(role="model", parts=[gtypes.Part.from_text(text="ответ 3")]),
            ]
            with patch.object(agent, "_summarize_dropped_history_async") as m_sum:
                agent._trim_history(max_turns=2)
                self.assertEqual(m_sum.call_count, 1)

            agent.reset()
            self.assertEqual(agent._rolling_summary, "")
            self.assertFalse(sum_file.exists())

    def test_extract_wake_command_require_start_blocks_mid_sentence(self) -> None:
        self.assertEqual(
            extract_wake_command("Пятница, включи музыку", {"пятница"}, require_start=True),
            (True, "включи музыку"),
        )
        self.assertEqual(
            extract_wake_command("Эй, Пятница, пауза", {"пятница"}, require_start=True),
            (True, "пауза"),
        )
        self.assertEqual(
            extract_wake_command("в ролике сказали что завтра пятница будет дождь", {"пятница"}, require_start=True),
            (False, ""),
        )
        self.assertEqual(
            extract_wake_command("уже пятница вечер", {"пятница"}, require_start=True),
            (False, ""),
        )

    def test_dg_live_does_not_wake_on_unconfirmed_interim(self) -> None:
        vl = VoiceListener(on_utterance=lambda b: None)
        with (
            patch.object(vl_mod, "duck_audio"),
            patch.object(vl_mod, "_play_chime_async"),
        ):
            # Single-frame interim must not wake; non-match resets streak; 2nd consecutive interim wakes fast
            vl._on_dg_live_result("Пятница", False, False)
            self.assertFalse(vl._dg_live_armed)
            vl._on_dg_live_result("какая погода", False, False)
            self.assertFalse(vl._dg_live_armed)
            vl._on_dg_live_result("Пятница", False, False)
            self.assertFalse(vl._dg_live_armed)
            vl._on_dg_live_result("Пятница", False, False)
            self.assertTrue(vl._dg_live_armed)

    def test_extract_wake_blocks_casual_day_of_week_and_similar_words(self) -> None:
        for bad in (
            "Пятница сегодня",
            "Пятница тринадцатое",
            "ну пятница скоро",
            "да пятница",
            "пятки болят",
            "пьяница",
        ):
            self.assertEqual(extract_wake_command(bad, {"пятница"}, require_start=True), (False, ""), bad)
        self.assertEqual(
            extract_wake_command("Слушай, Пятница, что нового?", {"пятница"}, require_start=True),
            (True, "что нового"),
        )

    def test_dg_live_interim_resets_flush_timer_and_does_not_cutoff(self) -> None:
        dispatched: list[str] = []
        vl = VoiceListener(on_utterance=lambda b: None, on_direct_text=lambda t: dispatched.append(t))
        try:
            with (
                patch.object(vl_mod, "duck_audio"),
                patch.object(vl_mod, "_play_chime_async"),
            ):
                vl._on_dg_live_result("Пятница слушай", True, False)
                t1 = vl._dg_flush_timer
                self.assertIsNotNone(t1)
                vl._on_dg_live_result("Пятница слушай я тут подумал", False, False)
                t2 = vl._dg_flush_timer
                self.assertIsNotNone(t2)
                self.assertIsNot(t1, t2)
                self.assertEqual(dispatched, [])
        finally:
            vl._cancel_dg_flush_timer()

    def test_short_contextual_followups_keep_tools_enabled(self) -> None:
        for q in ("а сонечка?", "а женя?", "а что она?", "сонечка?", "и он?"):
            self.assertFalse(FridayAgent._is_pure_knowledge_or_chat_query(q), q)
        for q in (
            "кто такой Эйнштейн?",
            "что написал сява репер",
            "привет",
            "объясни что такое докер",
            "да просто пообщаться пришел",
            "хорошо крутышка",
        ):
            self.assertTrue(FridayAgent._is_pure_knowledge_or_chat_query(q), q)

    def test_smart_dialog_window_blocks_media_and_allows_questions(self) -> None:
        for cmd in ("включи сериал Пацаны 2 серию", "включи музыку", "следующий трек", "спасибо", "я отошёл"):
            self.assertFalse(should_open_dialog_window(cmd, "Готово."), cmd)
        self.assertTrue(should_open_dialog_window("что писал Сява", "Последнее от Сява: привет"))
        self.assertTrue(should_open_dialog_window("включи музыку", "Закинула черновик, отправлять?"))

        vl = VoiceListener(on_utterance=lambda b: None)
        with (
            patch.object(vl_mod, "get_audio_mode", return_value="speakers"),
            patch.object(vl_mod, "is_bridge_connected", return_value=False),
            patch.object(vl_mod, "is_spicetify_connected", return_value=True),
            patch.object(vl_mod, "spicetify_now_playing", return_value={"is_playing": True}),
        ):
            self.assertFalse(vl.open_dialog_window(10))

        with (
            patch.object(vl_mod, "get_audio_mode", return_value="speakers"),
            patch.object(vl_mod, "is_bridge_connected", return_value=False),
            patch.object(vl_mod, "is_spicetify_connected", return_value=False),
        ):
            self.assertTrue(vl.open_dialog_window(10))

    def test_ayugram_unread_filters_channels_groups_and_bots(self) -> None:
        class _FakeDlg:
            def __init__(self, name: str, unread: int, *, is_user: bool = False, is_group: bool = False, is_bot: bool = False) -> None:
                self.name = name
                self.unread_count = unread
                self.is_user = is_user
                self.is_group = is_group
                self.entity = types.SimpleNamespace(id=100, username="u", bot=is_bot)

        class _FakeMsg:
            def __init__(self, text: str) -> None:
                self.text = text
                self.message = text

        class _FakeClient:
            async def iter_dialogs(self, limit: int = 60, archived: bool = False):
                self._archived_arg = archived
                for d in (
                    _FakeDlg("Новостной Канал", 2000, is_user=False, is_group=False),
                    _FakeDlg("Флудилка Группа", 500, is_user=False, is_group=True),
                    _FakeDlg("Служебный Бот", 10, is_user=True, is_bot=True),
                    _FakeDlg("Сонечка", 1, is_user=True, is_bot=False),
                ):
                    yield d

            async def iter_messages(self, entity, limit: int = 3):
                yield _FakeMsg("Привет, зай!")

        bridge = AyuGramBridge()
        bridge._clients["Александр личный"] = _FakeClient()  # type: ignore[assignment]
        res = asyncio.run(bridge._read_unread_async(include_groups=False))
        chats = res.get("unread_chats") or []
        self.assertEqual(len(chats), 1)
        self.assertEqual(chats[0]["chat"], "Сонечка")

    def test_silent_web_search_parses_rss_and_routes_fresh_queries(self) -> None:
        self.assertFalse(FridayAgent._is_pure_knowledge_or_chat_query("какие новые модели gemini сейчас вышли?"))
        self.assertFalse(FridayAgent._is_pure_knowledge_or_chat_query("посмотри в инете курс биткоина"))
        rss_xml = (
            "<rss><channel><item><title>Gemini 3.8 вышла сегодня</title>"
            "<description>&lt;b&gt;Новая&lt;/b&gt; модель Google</description>"
            "<link>https://example.com/news</link><pubDate>2026</pubDate></item></channel></rss>"
        )
        items = parse_rss_items(rss_xml, source_tag="google_news")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Gemini 3.8 вышла сегодня")
        self.assertEqual(items[0]["snippet"], "Новая модель Google")

    def test_tts_cache_limit_ipv4_connector_and_canned_phrases(self) -> None:
        self.assertGreaterEqual(TTS_CACHE_MAX_CHARS, 240)
        away_msg = (
            "Хорошо, режим автоответчика включён. Если напишут VIP-контакты — пообщаюсь с ними сама "
            "с подписью «Пятница, ИИ-ассистент»."
        )
        self.assertIn(away_msg, INSTANT_CONFIRM_PHRASES)
        self.assertLessEqual(len(away_msg), TTS_CACHE_MAX_CHARS)

        async def _check() -> dict[str, object]:
            return _build_edge_comm_kwargs("ru-RU-SvetlanaNeural", "+6%", "socks5://127.0.0.1:1080")

        kw = asyncio.run(_check())
        self.assertEqual(kw["connect_timeout"], 4)
        self.assertIn("connector", kw)
        self.assertEqual(getattr(kw["connector"], "_family", None), socket.AF_INET)

        # Leading silence trimmer removes silent prefix while preserving speech samples
        import struct
        silent = struct.pack("<2000h", *([0] * 2000))
        speech = struct.pack("<500h", *([1200] * 500))
        trimmed = _trim_leading_silence_pcm(silent + speech, threshold=240, pad_ms=10.0)
        self.assertLess(len(trimmed), len(silent + speech))
        self.assertGreaterEqual(len(trimmed), len(speech))

        sp = TarsSpeaker()
        cl1 = sp._get_fish_client()
        cl2 = sp._get_fish_client()
        self.assertIs(cl1, cl2)
        cl1.close()

    def test_series_stemming_fast_router_and_not_available_guard(self) -> None:
        self.assertEqual(_ru_search_stem_query("игру престолов"), "игр престол")
        els = parse_dom_elements(
            '[0:10] a "Игра престолов 2019: Последний дозор" (https://v17.fanfilm4k.media/20071-igra-prestolov-poslednij-dozor-2019.html)\n'
            '[0:11] a "Игра престолов 4K UHD" (https://v17.fanfilm4k.media/3317-igra-prestolov-4k-uhd.html)'
        )
        best = _find_best_link(els, "игру престолов")
        self.assertIsNotNone(best)
        assert best is not None
        self.assertEqual(best["ref"], "0:11")

        calls: list[dict[str, object]] = []

        def _fake_switch(**kwargs):
            calls.append(kwargs)
            return {"status": "ok"}

        with (
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(fr, "switch_active_tab_episode", side_effect=_fake_switch),
        ):
            r1 = fr.try_fast_route("3-ий сезон 5-ую серию")
            r2 = fr.try_fast_route("включи 2 сезон")
        self.assertEqual(r1, "Включила 5 серию.")
        self.assertEqual(r2, "Включила 2 сезон.")
        self.assertEqual(calls[0], {"episode": 5, "season": 3, "from_start": False, "fullscreen": False})
        self.assertEqual(calls[1], {"episode": 0, "season": 2, "from_start": False, "fullscreen": False})

        with (
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(fr, "_pick_saved_media_site_url", return_value="https://v17.fanfilm4k.media/"),
            patch.object(fr, "run_site_media_recipe", return_value={"status": "not_available", "reason": "Доступен только 1 сезон."}),
        ):
            r3 = fr.try_fast_route("открой мне сериал, игру престолов, 3-ий сезон, 5-ую серию")
        self.assertEqual(r3, "Доступен только 1 сезон.")

    def test_ayugram_account_alias_desktop_check_and_truth_tracker(self) -> None:
        bridge = AyuGramBridge()
        bridge._accounts = {
            "Dreadly рабочий": {"name": "Dreadly", "username": "dread1y"},
            "Александр личный": {"name": "Александр", "username": "wishL1"},
        }
        bridge._clients = {
            "Dreadly рабочий": object(),  # type: ignore[dict-item]
            "Александр личный": object(),  # type: ignore[dict-item]
        }
        self.assertEqual(bridge._resolve_account_label("основной"), "Александр личный")
        self.assertEqual(bridge._resolve_account_label("на личном аккаунте"), "Александр личный")
        self.assertEqual(bridge._resolve_account_label("рабочем"), "Dreadly рабочий")

        with (
            patch("os.path.isfile", return_value=True),
            patch.object(bridge, "find_contact", return_value={"matches": [{"name": "Сява", "username": "@syava", "entity_id": 55, "account": "Александр личный"}]}),
            patch.object(ab_mod, "_detect_desktop_ayugram_window", return_value=(12345, "\u200eDreadly (2)")),
        ):
            res = bridge.open_in_ayugram(contact="Сява", account="личном")
        self.assertEqual(res["status"], "account_switch_required")

        with (
            patch("os.path.isfile", return_value=True),
            patch.object(bridge, "find_contact", return_value={"matches": []}),
        ):
            res_nf = bridge.open_in_ayugram(contact="НесуществующийКонтакт", account="личный")
        self.assertEqual(res_nf["status"], "not_found")

        tr_ag = _TurnTruthTracker("открой его на личном аккаунте")
        tr_ag.record("ayugram", {"action": "open", "account": "личный"}, {"status": "account_switch_required", "error": "Другой аккаунт"})
        verdict, _ = tr_ag.evaluate_reply("Открыла на личном.")
        self.assertIn(verdict, {"nudge", "replace"})

        tr_ep = _TurnTruthTracker("включи 3 сезон 5 серию")
        tr_ep.record("browser", {"action": "play_site_media"}, {"status": "not_available", "reason": "Нет 3 сезона"})
        tr_ep.record("browser", {"action": "video", "text": "play"}, {"status": "ok"})
        verdict_ep, _ = tr_ep.evaluate_reply("Готово.")
        self.assertIn(verdict_ep, {"nudge", "replace"})

    def test_compact_dialog_island_oblique_block_mid_speech_and_dialog_dg(self) -> None:
        isl = DynamicIsland()
        s = isl._scale
        w, h, lines = isl._compute_layout("dialog", "", 0.0)
        self.assertLess(w, 160.0 * s)
        self.assertLess(h, 34.0 * s)
        self.assertEqual(lines, [])
        img = isl.render_frame_image("dialog", lines, int(round(w)), int(round(h)), 1.5, progress=0.5)
        self.assertGreater(img.width, 0)
        self.assertGreater(img.height, 0)

        w_l, h_l, l_lines = isl._compute_layout("listening", "Слушаю...", 0.0)
        self.assertLessEqual(h_l, 32.0 * s)
        self.assertEqual(len(l_lines), 1)

        w_1, h_1, lines_1 = isl._compute_layout("done", "Готово, включила музыку.", 420.0)
        self.assertLessEqual(h_1, 35.0 * s)
        self.assertEqual(len(lines_1), 1)
        img_1 = isl.render_frame_image("done", lines_1, int(round(w_1)), int(round(h_1)), 1.2, elapsed_ms=420.0, progress=0.7)
        self.assertGreater(img_1.width, 0)
        self.assertGreater(img_1.height, 0)

        long_txt = "Ответила Сонечке в личку, что ты сейчас занят и освободишься примерно через полчаса."
        w_2, h_2, lines_2 = isl._compute_layout("done", long_txt, 850.0)
        self.assertLessEqual(h_2, 50.0 * s)
        self.assertEqual(len(lines_2), 2)
        img_2 = isl.render_frame_image("done", lines_2, int(round(w_2)), int(round(h_2)), 1.2, elapsed_ms=850.0)
        self.assertGreater(img_2.width, 0)
        self.assertGreater(img_2.height, 0)

        self.assertEqual(
            extract_wake_command("пятницу иногда надо долго ждать", {"пятница", "пятницу"}, require_start=True),
            (False, ""),
        )
        self.assertEqual(
            extract_wake_command("Пятница, включи музыку", {"пятница"}, require_start=True),
            (True, "включи музыку"),
        )

        dispatched: list[str] = []
        vl = VoiceListener(on_utterance=lambda b: None, on_direct_text=lambda t: dispatched.append(t))
        try:
            with (
                patch.object(vl_mod, "duck_audio"),
                patch.object(vl_mod, "_play_chime_async"),
                patch.object(vl_mod, "get_audio_mode", return_value="headphones"),
            ):
                # Continuous finalized idle monologue right before "Пятница ..." must NOT wake
                vl._on_dg_live_result("просто говорил тебе", True, False)
                vl._on_dg_live_result("Пятница потом посмотрим", True, True)
                self.assertFalse(vl._dg_live_armed)

                # Explicit attention prefix wakes immediately (dispatches instant command 'пауза')
                vl._on_dg_live_result("Эй, Пятница, пауза", True, True)
                self.assertTrue(vl._dg_live_armed or ("пауза" in dispatched))
                vl._busy = False
                vl._dg_live_armed = False
                vl._dg_pending_parts.clear()
                vl._dg_live_latest_cmd = ""
                vl._cancel_dg_flush_timer()

                # Active dialog window accepts follow-up via Deepgram Live without wake word
                vl._dialog_until = time.monotonic() + 10.0
                vl._on_dg_live_result("а что завтра?", True, True)
                self.assertTrue(vl._dg_live_armed)
                self.assertEqual(vl._dialog_until, 0.0)
                vl._cancel_dg_flush_timer()

                # Hybrid local wake immediately arms live listener
                vl._dg_live_armed = False
                vl._arm_live_from_local_wake()
                self.assertTrue(vl._dg_live_armed)
        finally:
            vl._cancel_dg_flush_timer()

    def test_revolutionary_fast_routes_layout_math_browser_audio_progress_and_phone(self) -> None:
        # 1. Keyboard layout flip EN <-> RU
        self.assertEqual(convert_keyboard_layout("ghbdtn"), "привет")
        self.assertEqual(convert_keyboard_layout("привет"), "ghbdtn")

        # 2. Instant local time/date and math calculator
        self.assertRegex(fr.try_fast_route("Сколько времени?") or "", r"^Сейчас \d\d:\d\d\.$")
        self.assertIn("Сегодня ", fr.try_fast_route("Какое сегодня число?") or "")
        self.assertEqual(fr.try_fast_route("Сколько будет 27 умножить на 13?"), "351.")
        self.assertEqual(fr.try_fast_route("15 процентов от 4500"), "675.")
        self.assertEqual(fr.try_fast_route("корень из 144"), "12.")

        # 3. Browser fast routes (reload, mute tab, copy link, YouTube/Google search, reopen tab)
        with (
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(fr, "browser_reload_tab", return_value={"status": "ok"}),
            patch.object(fr, "browser_mute_tab", return_value={"status": "ok", "muted": True}),
            patch.object(fr, "browser_list_tabs", return_value={"tabs": [{"id": 1, "active": True, "url": "https://example.com"}]}),
            patch.object(fr, "write_clipboard_text", return_value={"status": "ok"}),
            patch.object(fr, "browser_open_url", return_value={"status": "ok"}) as m_open,
            patch.object(fr, "send_hotkey_combo", return_value={"status": "ok"}) as m_hot,
            patch.object(fr, "focus_or_open_app", return_value={"status": "focused_existing"}),
        ):
            self.assertEqual(fr.try_fast_route("обнови страницу"), "Обновила.")
            self.assertEqual(fr.try_fast_route("выключи звук на этой вкладке"), "Убрала звук на вкладке.")
            self.assertEqual(fr.try_fast_route("скопируй ссылку"), "Ссылка в буфере обмена.")
            self.assertEqual(fr.try_fast_route("верни закрытую вкладку"), "Вернула вкладку.")
            self.assertTrue(m_hot.called)
            self.assertIn("lofi", fr.try_fast_route("найди на ютубе lofi") or "")
            self.assertIn("курс евро", fr.try_fast_route("погугли курс евро") or "")
            self.assertGreaterEqual(m_open.call_count, 2)

        # 4. Direct AyuGram open & non-destructive away status peek
        set_ayugram_away_mode(True)
        record_away_reply("Сонечка", "Александр личный", "Привет", "Привет!")
        try:
            with patch.object(fr, "ayugram_open_chat", return_value={"status": "ok", "opened_chat": "Сява"}):
                self.assertEqual(fr.try_fast_route("открой чат с Сявой на личном аккаунте"), "Открыла чат с Сява.")
            st_rep = fr.try_fast_route("сколько там ответов на автоответчике") or ""
            self.assertIn("1", st_rep)
            self.assertEqual(len(ab_mod.peek_away_report()), 1)
        finally:
            set_ayugram_away_mode(False)

        # 5. Playback device matcher (headphones vs speakers)
        devs = [
            {"id": "spk1", "name": "Speaker (Realtek(R) Audio)", "is_default": True},
            {"id": "hp1", "name": "Headphones (HyperX Cloud II)", "is_default": False},
        ]
        self.assertEqual((_match_playback_device(devs, "headphones") or {}).get("id"), "hp1")
        self.assertEqual((_match_playback_device(devs, "speakers") or {}).get("id"), "spk1")

        # 6. Watch progress bookmarking
        with tempfile.TemporaryDirectory() as tmpdir:
            wp_file = Path(tmpdir) / "wp.json"
            with patch("friday.tools.site_recipes.browser_inspect_player", return_value={
                "status": "ok",
                "title": "Игра престолов смотреть онлайн в 4K UHD — Brave",
                "url": "https://v17.fanfilm4k.media/3317-igra-prestolov-4k-uhd.html",
                "season": 3,
                "episode": 5,
                "current_time": 1240.0,
            }):
                sv = save_active_watch_progress(store_path=wp_file)
            self.assertEqual(sv["status"], "ok")
            got = get_watch_progress("престолов", store_path=wp_file)
            self.assertEqual(got["season"], 3)
            self.assertEqual(got["episode"], 5)

        # 7. Dynamic Island live audio level equalizer
        isl = DynamicIsland()
        isl.set_audio_level(0.8)
        self.assertAlmostEqual(isl._audio_level, 0.8, places=2)
        img_eq = isl.render_frame_image("dialog", [], 140, 35, 1.0, progress=0.6, audio_level=0.8)
        self.assertGreater(img_eq.width, 0)

        # 8. Telegram phone voice screenshot cleanup & remote away toggle
        with tempfile.TemporaryDirectory() as tmpdir:
            bot = TelegramRemoteBot(downloads_dir=Path(tmpdir))
            with (
                patch("friday.tools.telegram_bot.get_telegram_bot_owner_id", return_value=777),
                patch.object(bot, "_download_file_bytes", return_value=(b"oggbytes", "v.ogg")),
                patch.object(bot, "_transcribe_phone_voice", return_value="Пятница, сделай скрин экрана, что там качается."),
                patch("friday.tools.telegram_bot.capture_active_window_screenshot", return_value={"_image_jpeg": b"jpgdata"}),
                patch.object(bot, "_send_photo") as m_photo,
                patch.object(bot, "_send_text"),
            ):
                bot.handle_message(
                    {"chat": {"id": 777}, "from": {"id": 777}, "voice": {"file_id": "v1"}},
                    client=object(),  # type: ignore[arg-type]
                    token="tok",
                )
                self.assertEqual(m_photo.call_count, 1)

            fb_on, _ = bot._execute_remote_action("act:away_toggle", None, "", 0)
            self.assertIn("включён", fb_on)
            self.assertTrue(is_ayugram_away_mode())
            fb_off, _ = bot._execute_remote_action("act:away_toggle", None, "", 0)
            self.assertIn("выключен", fb_off)
            self.assertFalse(is_ayugram_away_mode())

        # 9. Reply suggestions quick selection ("отправь второй вариант")
        ag = FridayAgent(api_key="", persist_history=False)
        ag._last_reply_suggestions = {
            "ts": time.time(),
            "sender": "Сонечка",
            "account": "Александр личный",
            "options": ["Вариант 1", "Да, буду к девяти!", "Занят сейчас"],
        }
        with patch("friday.tools.ayugram_bridge.ayugram_send_message", return_value={"status": "needs_confirmation"}) as m_send:
            rep_pick = ag.ask("отправь второй вариант")
        self.assertIn("Да, буду к девяти!", rep_pick)
        m_send.assert_called_once()

    def test_long_profile_prompt_limit_and_pinned_tab_protection(self) -> None:
        import friday.core.memory as mem_mod

        long_prof = "# Профиль\nFanFilm4K (https://v17.fanfilm4k.media/)\n" + ("Информация о пользователе. " * 110) + "\nКонец_профиля_370Z"
        with (
            patch.object(mem_mod, "load_profile_md", return_value=long_prof),
            patch.object(mem_mod, "load_memories", return_value={}),
        ):
            formatted = mem_mod.format_memories_for_prompt()
        self.assertIn("FanFilm4K", formatted)
        self.assertIn("Конец_профиля_370Z", formatted)

        with (
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(
                fr,
                "browser_close_tab",
                return_value={"status": "protected", "error": "Эта вкладка закреплена — закрывать закреплённые вкладки запрещено."},
            ),
        ):
            rep = fr.try_fast_route("закрой эту вкладку")
        self.assertIsNotNone(rep)
        assert rep is not None
        self.assertIn("закреплен", rep.lower())

    def test_voiceprint_enrollment_verification_and_wake_gate(self) -> None:
        import json as _json
        import struct as _struct
        import numpy as _np
        from friday.voice.voiceprint import VoiceprintEngine

        class _FakeStream:
            def __init__(self) -> None:
                self.samples = _np.empty(0, dtype=_np.float32)

            def accept_waveform(self, sample_rate: int, waveform: _np.ndarray) -> None:
                self.samples = _np.asarray(waveform, dtype=_np.float32).reshape(-1)

            def input_finished(self) -> None:
                return

        class _FakeExtractor:
            def create_stream(self) -> _FakeStream:
                return _FakeStream()

            def is_ready(self, stream: _FakeStream) -> bool:
                return stream.samples.size >= 4000

            def compute(self, stream: _FakeStream) -> _np.ndarray:
                mean_abs = float(_np.mean(_np.abs(stream.samples)))
                zcr = float(_np.mean(_np.abs(_np.diff(_np.signbit(stream.samples).astype(_np.float32)))))
                # Separate low-freq (~owner) vs high-freq (~impostor) waveforms orthogonally
                return _np.array([1.0 if zcr < 0.08 else 0.0, 1.0 if zcr >= 0.08 else 0.0, mean_abs, 0.2], dtype=_np.float32)

        def _make_tone(freq_hz: float, sec: float = 2.0, amp: int = 6000) -> bytes:
            t = _np.linspace(0.0, sec, int(16000 * sec), endpoint=False)
            sig = _np.clip(_np.round(amp * _np.sin(2.0 * _np.pi * freq_hz * t)), -32768, 32767).astype(_np.int16)
            return sig.tobytes()

        owner_pcm = _make_tone(200.0, sec=2.2)
        impostor_pcm = _make_tone(2400.0, sec=1.2)
        silent_pcm = _struct.pack("<16000h", *([0] * 16000))

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            model_file = tmp / "fake_vp.onnx"
            model_file.write_bytes(b"0" * 1_200_000)
            data_file = tmp / "voiceprint.npz"

            eng = VoiceprintEngine(model_path=model_file, data_path=data_file, extractor=_FakeExtractor())
            self.assertFalse(eng.is_enrolled)

            # Silent clip must fail enrollment
            bad_res = eng.enroll_from_pcm(silent_pcm)
            self.assertFalse(bad_res["ok"])

            # Valid owner speech enrolls cleanly & persists to .npz
            res = eng.enroll_from_pcm(owner_pcm)
            self.assertTrue(res["ok"])
            self.assertTrue(eng.is_enrolled)
            self.assertTrue(data_file.is_file())

            # Reload from disk into a fresh instance
            eng2 = VoiceprintEngine(model_path=model_file, data_path=data_file, extractor=_FakeExtractor())
            self.assertTrue(eng2.is_enrolled)
            ok_own, sc_own, rsn_own = eng2.verify_pcm(_make_tone(200.0, sec=1.2), threshold=0.55)
            self.assertTrue(ok_own)
            self.assertGreater(sc_own, 0.90)
            self.assertEqual(rsn_own, "ok")

            ok_imp, sc_imp, _ = eng2.verify_pcm(impostor_pcm, threshold=0.55)
            self.assertFalse(ok_imp)
            self.assertLess(sc_imp, 0.30)

            # Append mode increases bank size
            res_app = eng2.enroll_from_pcm(_make_tone(210.0, sec=1.8), append=True)
            self.assertTrue(res_app["ok"])
            self.assertGreater(res_app["total_windows"], res["total_windows"])

            # Clear removes file and resets state
            clr = eng2.clear()
            self.assertTrue(clr["ok"])
            self.assertFalse(eng2.is_enrolled)
            self.assertFalse(data_file.exists())

            # Wire VoiceListener wake gate: rejects impostor, accepts owner
            eng.enroll_from_pcm(owner_pcm)
            vl = VoiceListener(on_utterance=lambda b: None)
            vl._voiceprint = eng
            grammar_words = set(_json.loads(vl._build_wake_grammar()))
            self.assertTrue({"пятницу", "пятнадцать", "понятно"}.issubset(grammar_words))

            with (
                patch.object(vl_mod, "is_voiceprint_enabled", return_value=True),
                patch.object(vl_mod, "get_voiceprint_threshold", return_value=0.55),
                patch.object(vl_mod, "duck_audio"),
                patch.object(vl_mod, "_play_chime_async"),
            ):
                vl._speaker_ring.clear()
                vl._speaker_ring.append(impostor_pcm)
                self.assertFalse(vl._verify_owner_voice("vosk_live"))
                vl._on_dg_live_result("Пятница, включи музыку", True, True)
                self.assertFalse(vl._dg_live_armed)

                vl._speaker_ring.clear()
                vl._speaker_ring.append(_make_tone(200.0, sec=1.2))
                self.assertTrue(vl._verify_owner_voice("vosk_live"))
                vl._on_dg_live_result("Пятница, включи музыку", True, True)
                self.assertTrue(vl._dg_live_armed)
                vl._cancel_dg_flush_timer()

    def test_local_vosk_wake_rejects_english_music_and_ascii_grammar(self) -> None:
        import json as _json

        vl = VoiceListener(on_utterance=lambda b: None)
        vl._wake_words = {"пятница", "пятничка", "friday", "tars"}
        grammar_words = set(_json.loads(vl._build_wake_grammar()))
        self.assertNotIn("friday", grammar_words)
        self.assertNotIn("tars", grammar_words)
        self.assertIn("пятница", grammar_words)
        self.assertIn("[unk]", grammar_words)

        # Very quiet background speaker bleed (peak ~150) must NOT get boosted
        import numpy as _np
        t = _np.linspace(0.0, 0.1, 1600, endpoint=False)
        quiet_wave = _np.round(150.0 * _np.sin(2.0 * _np.pi * 400.0 * t)).astype(_np.int16)
        filtered = _np.frombuffer(vl_mod._filter_for_wake(quiet_wave.tobytes()), dtype=_np.int16)
        self.assertLessEqual(int(_np.max(_np.abs(filtered))), 250)

        # Full-vocab cross-check rejects non-wake / English gibberish and accepts real wake
        vl._model = object()  # type: ignore[assignment]
        vl._pre_roll.clear()
        vl._pre_roll.append(quiet_wave.tobytes())
        with patch.object(vl, "_decode_pre_roll_local_vosk", return_value="ту зе найт"):
            self.assertFalse(vl._verify_local_vosk_wake())
        with patch.object(vl, "_decode_pre_roll_local_vosk", return_value=""):
            self.assertFalse(vl._verify_local_vosk_wake())
        with patch.object(vl, "_decode_pre_roll_local_vosk", return_value="эй пятница"):
            self.assertTrue(vl._verify_local_vosk_wake())

    def test_voiceprint_google_wizard_clips_and_distractors(self) -> None:
        import json as _json
        import numpy as _np
        from friday.voice.voiceprint import WIZARD_STEPS, VoiceprintEngine

        self.assertEqual(len(WIZARD_STEPS), 5)
        self.assertTrue(WIZARD_STEPS[-1]["wait_trigger"])

        vl = VoiceListener(on_utterance=lambda b: None)
        grammar_words = set(_json.loads(vl._build_wake_grammar()))
        self.assertTrue({"разница", "задница", "пятно", "пять"}.issubset(grammar_words))

        class _FakeStream:
            def __init__(self) -> None:
                self.samples = _np.empty(0, dtype=_np.float32)

            def accept_waveform(self, sample_rate: int, waveform: _np.ndarray) -> None:
                self.samples = _np.asarray(waveform, dtype=_np.float32).reshape(-1)

            def input_finished(self) -> None:
                return

        class _FakeExtractor:
            def create_stream(self) -> _FakeStream:
                return _FakeStream()

            def is_ready(self, stream: _FakeStream) -> bool:
                return stream.samples.size >= 4000

            def compute(self, stream: _FakeStream) -> _np.ndarray:
                zcr = float(_np.mean(_np.abs(_np.diff(_np.signbit(stream.samples).astype(_np.float32)))))
                return _np.array([1.0 if zcr < 0.08 else 0.0, 1.0 if zcr >= 0.08 else 0.0, 0.2], dtype=_np.float32)

        def _tone(hz: float, sec: float = 1.9) -> bytes:
            t = _np.linspace(0.0, sec, int(16000 * sec), endpoint=False)
            return _np.clip(_np.round(6000.0 * _np.sin(2.0 * _np.pi * hz * t)), -32768, 32767).astype(_np.int16).tobytes()

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            mf = tmp / "fake_vp.onnx"
            mf.write_bytes(b"0" * 1_200_000)
            df = tmp / "voiceprint.npz"
            eng = VoiceprintEngine(model_path=mf, data_path=df, extractor=_FakeExtractor())
            res = eng.enroll_from_clips([_tone(180.0), _tone(195.0), _tone(210.0), _tone(220.0)])
            self.assertTrue(res["ok"])
            self.assertEqual(res["clips_used"], 4)
            self.assertGreaterEqual(res["total_windows"], 4)
            ok_own, sc_own, _ = eng.verify_pcm(_tone(200.0, 1.2), threshold=0.55)
            self.assertTrue(ok_own)
            self.assertGreater(sc_own, 0.90)
            ok_imp, _, _ = eng.verify_pcm(_tone(2500.0, 1.2), threshold=0.55)
            self.assertFalse(ok_imp)

    def test_voiceprint_vad_rejects_noise_and_prunes_outliers(self) -> None:
        import numpy as _np
        from friday.voice.voiceprint import (
            VOICEPRINT_PROFILE_VERSION,
            VoiceprintEngine,
            _cosine_score,
        )

        # 1. _cosine_score top-3 mean prevents a single corrupted bank vector from hijacking the score
        cent = _np.array([1.0, 0.0, 0.0], dtype=_np.float32)
        bank = _np.array(
            [
                [1.0, 0.0, 0.0],
                [1.0, 0.0, 0.0],
                [1.0, 0.0, 0.0],
                [1.0, 0.0, 0.0],
                [0.0, 1.0, 0.0],  # single outlier matching probe orthogonally
            ],
            dtype=_np.float32,
        )
        probe = _np.array([0.0, 1.0, 0.0], dtype=_np.float32)
        self.assertLess(_cosine_score(probe, cent, bank), 0.15)

        # 2. Silero VAD (if available in env) + real profile_version tracking & legacy needs_reenroll detection
        class _DummyExtractor:
            def create_stream(self) -> list[Any]:
                return []

            def is_ready(self, _stream: Any) -> bool:
                return True

            def compute(self, _stream: Any) -> _np.ndarray:
                return _np.array([1.0, 0.0, 0.0, 0.0], dtype=_np.float32)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            mf = tmp / "fake_vp.onnx"
            mf.write_bytes(b"0" * 1_200_000)
            df = tmp / "voiceprint.npz"

            # Legacy v1 .npz without profile_version triggers needs_reenroll=True
            _np.savez(
                df,
                centroid=_np.array([1.0, 0.0, 0.0, 0.0], dtype=_np.float32),
                bank=_np.array([[1.0, 0.0, 0.0, 0.0]], dtype=_np.float32),
                updated_at=_np.array([1234.0], dtype=_np.float64),
            )
            eng_leg = VoiceprintEngine(model_path=mf, data_path=df, extractor=_DummyExtractor(), use_vad=False)
            self.assertEqual(eng_leg.status()["profile_version"], 1)
            self.assertTrue(eng_leg.status()["needs_reenroll"])

            # Writing a new bank records VOICEPRINT_PROFILE_VERSION and clears needs_reenroll
            saved = eng_leg._finalize_bank_save(
                [_np.array([1.0, 0.0, 0.0, 0.0], dtype=_np.float32)],
                append=False,
                voiced_sec=2.0,
                clips_used=1,
            )
            self.assertTrue(saved["ok"])
            self.assertEqual(saved["profile_version"], VOICEPRINT_PROFILE_VERSION)
            self.assertFalse(eng_leg.status()["needs_reenroll"])

            # Explicit use_vad=True must reject pure white noise via Silero VAD (when silero_vad.onnx is present)
            from friday.voice.wake_vad import create_silero_vad as _create_silero_vad

            try:
                _vad_probe = _create_silero_vad()
            except Exception:
                _vad_probe = None
            if _vad_probe is not None:
                eng_vad = VoiceprintEngine(model_path=mf, data_path=df, extractor=_DummyExtractor(), use_vad=True, vad=_vad_probe)
                rng = _np.random.default_rng(9)
                white_noise = _np.clip(rng.normal(0.0, 0.08, 16000 * 3) * 32767.0, -32768, 32767).astype(_np.int16).tobytes()
                matched_n, score_n, reason_n = eng_vad.verify_pcm(white_noise, threshold=0.58)
                self.assertFalse(matched_n)
                self.assertEqual(score_n, 0.0)
                self.assertEqual(reason_n, "too_short")

        # 3. Real ONNX speaker model smoke check when model & cached wav exist locally
        from friday.config import PROJECT_ROOT

        real_model = PROJECT_ROOT / "models" / "voiceprint" / "wespeaker_en_voxceleb_resnet34_LM.onnx"
        sample_wavs = sorted((PROJECT_ROOT / "cache").glob("*.wav"))
        if real_model.is_file() and real_model.stat().st_size > 1_000_000 and len(sample_wavs) >= 2:
            import miniaudio as _miniaudio
            from scipy.signal import resample as _resample

            with tempfile.TemporaryDirectory() as tmpdir:
                df_real = Path(tmpdir) / "vp_real.npz"
                eng_real = VoiceprintEngine(model_path=real_model, data_path=df_real, use_vad=True)
                dec = _miniaudio.decode_file(
                    str(sample_wavs[0]),
                    output_format=_miniaudio.SampleFormat.SIGNED16,
                    nchannels=1,
                    sample_rate=16000,
                )
                speech_f = _np.frombuffer(dec.samples.tobytes(), dtype=_np.int16).astype(_np.float32) / 32768.0
                if speech_f.size >= 16000:
                    rng = _np.random.default_rng(77)
                    noisy_enroll = rng.normal(0.0, 0.02, speech_f.size + 16000)
                    noisy_enroll[8000 : 8000 + speech_f.size] += speech_f
                    enr = eng_real.enroll_from_pcm(
                        _np.clip(noisy_enroll * 32767.0, -32768, 32767).astype(_np.int16).tobytes()
                    )
                    self.assertTrue(enr["ok"], f"Real ONNX enrollment failed: {enr}")
                    m_noise, _, r_noise = eng_real.verify_pcm(
                        _np.clip(rng.normal(0.0, 0.06, 16000 * 3) * 32767.0, -32768, 32767).astype(_np.int16).tobytes()
                    )
                    self.assertFalse(m_noise)
                    self.assertEqual(r_noise, "too_short")

                    m_same, sc_same, _ = eng_real.verify_pcm(dec.samples.tobytes(), threshold=0.58)
                    shifted = _resample(speech_f, int(len(speech_f) / 1.45))
                    _, sc_shift, _ = eng_real.verify_pcm(
                        _np.clip(shifted * 32767.0, -32768, 32767).astype(_np.int16).tobytes(),
                        threshold=0.58,
                    )
                    self.assertTrue(m_same)
                    self.assertGreater(sc_same, sc_shift + 0.15)

    def test_tg_call_bridge_helpers_commands_and_fast_route(self) -> None:
        import struct as _struct
        import wave as _wave
        import io as _io
        from friday.tools.tg_call import (
            TelegramCallBridge,
            _classify_call_special_command,
            _pcm16_to_wav_bytes,
            _resolve_call_target_id,
        )

        self.assertEqual(_classify_call_special_command("скинь скрин"), "screenshot")
        self.assertEqual(_classify_call_special_command("пришли мне экран"), "screenshot")
        self.assertEqual(_classify_call_special_command("всё, отбой"), "hangup")
        self.assertEqual(_classify_call_special_command("положи трубку"), "hangup")
        self.assertEqual(_classify_call_special_command("спасибо, отправь ноутбук в сон"), "sleep_and_hangup")
        self.assertEqual(_classify_call_special_command("усыпи ноут"), "sleep_and_hangup")
        self.assertEqual(_classify_call_special_command("какая сегодня погода"), "")

        self.assertEqual(_resolve_call_target_id("12345678", 999), 12345678)
        self.assertEqual(_resolve_call_target_id("@wishL1", 999), "wishL1")
        self.assertEqual(_resolve_call_target_id("", 999), 999)
        self.assertIsNone(_resolve_call_target_id("", 0))

        pcm = _struct.pack("<160h", *([500] * 160))
        wav_bytes = _pcm16_to_wav_bytes(pcm, sr=16000)
        self.assertTrue(wav_bytes.startswith(b"RIFF"))
        with _wave.open(_io.BytesIO(wav_bytes), "rb") as wf:
            self.assertEqual(wf.getframerate(), 16000)
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getnframes(), 160)

        with patch.object(fr, "tg_call_owner", return_value={"ok": True}) as m_call:
            self.assertEqual(fr.try_fast_route("позвони мне"), "Звоню тебе в Telegram!")
            m_call.assert_called_once()

        bridge = TelegramCallBridge()
        with (
            patch("friday.tools.tg_call.get_telegram_bot_owner_id", return_value=777),
            patch("friday.tools.tg_call.get_tg_call_target", return_value=""),
        ):
            self.assertTrue(bridge._is_authorized_caller(777))
            self.assertFalse(bridge._is_authorized_caller(888))

        spoke: list[str] = []
        with (
            patch.object(bridge, "_speak_into_call", side_effect=lambda txt: (spoke.append(txt), 0.1)[1]),
            patch.object(bridge, "_wait_output_drained"),
            patch.object(bridge, "hangup") as m_hang,
            patch("friday.tools.tg_call.send_screenshot_to_phone", return_value={"status": "ok"}) as m_shot,
            patch("friday.tools.tg_call.sleep_pc_now", return_value={"status": "ok"}) as m_sleep,
            patch("friday.tools.tg_call.time.sleep"),
        ):
            res_shot = bridge._dispatch_call_text("скинь скрин")
            self.assertIn("скри", res_shot.lower())
            m_shot.assert_called_once()
            m_hang.assert_not_called()

            bridge._dispatch_call_text("отправь ноут в сон")
            m_hang.assert_called_once()
            m_sleep.assert_called_once()

    def test_tg_call_48k_upsample_config_and_vps_relay_rms(self) -> None:
        import math as _math
        import os as _os
        import struct as _struct
        import numpy as _np
        import friday.config as cfg
        from friday.tools.tg_call import (
            OUT_FRAME_BYTES,
            OUT_SAMPLE_RATE,
            _upsample_24k_to_48k_pcm,
        )
        from vps_call_relay.relay_server import OUT_FRAME_BYTES as RELAY_OUT_FRAME_BYTES, _calc_pcm_rms_py

        self.assertEqual(OUT_SAMPLE_RATE, 48000)
        self.assertEqual(OUT_FRAME_BYTES, 960)
        self.assertEqual(RELAY_OUT_FRAME_BYTES, 960)
        self.assertEqual(_upsample_24k_to_48k_pcm(b""), b"")
        self.assertEqual(_upsample_24k_to_48k_pcm(b"\x01"), b"")

        n24 = 2400  # 100 ms @ 24 kHz
        t = _np.arange(n24, dtype=_np.float32) / 24000.0
        pcm_24 = _np.clip(_np.round(8000.0 * _np.sin(2.0 * _np.pi * 440.0 * t)), -32768, 32767).astype(_np.int16).tobytes()
        pcm_48 = _upsample_24k_to_48k_pcm(pcm_24)
        self.assertEqual(len(pcm_48), len(pcm_24) * 2)
        arr_48 = _np.frombuffer(pcm_48, dtype=_np.int16)
        self.assertGreater(_np.max(_np.abs(arr_48)), 6000)

        silence = _struct.pack("<160h", *([0] * 160))
        self.assertEqual(_calc_pcm_rms_py(silence), 0.0)
        sine16 = _struct.pack("<160h", *[int(4000.0 * _math.sin(2.0 * _math.pi * i / 16.0)) for i in range(160)])
        rms_val = _calc_pcm_rms_py(sine16)
        self.assertGreater(rms_val, 2600.0)
        self.assertLess(rms_val, 3000.0)

        env_store: dict[str, str] = {}

        def _fake_upsert(key: str, value: str) -> None:
            env_store[key] = value
            _os.environ[key] = value

        orig_url = _os.environ.get("FRIDAY_TG_CALL_RELAY_URL")
        orig_tok = _os.environ.get("FRIDAY_TG_CALL_RELAY_TOKEN")
        try:
            with patch.object(cfg, "_upsert_env_var", side_effect=_fake_upsert), patch.object(cfg, "load_config"):
                self.assertEqual(cfg.save_tg_call_relay_url("ws://127.0.0.1:18790/ws"), "ws://127.0.0.1:18790/ws")
                self.assertEqual(cfg.get_tg_call_relay_url(), "ws://127.0.0.1:18790/ws")
                self.assertEqual(cfg.save_tg_call_relay_token("secret-tok"), "secret-tok")
                self.assertEqual(cfg.get_tg_call_relay_token(), "secret-tok")
        finally:
            if orig_url is None:
                _os.environ.pop("FRIDAY_TG_CALL_RELAY_URL", None)
            else:
                _os.environ["FRIDAY_TG_CALL_RELAY_URL"] = orig_url
            if orig_tok is None:
                _os.environ.pop("FRIDAY_TG_CALL_RELAY_TOKEN", None)
            else:
                _os.environ["FRIDAY_TG_CALL_RELAY_TOKEN"] = orig_tok

    def test_ru_datetime_helper_and_remote_stop_friday(self) -> None:
        from datetime import datetime as _dt
        from friday.core.agent import _format_ru_datetime_now

        self.assertIn("суббота, 28 ноября 2026", _format_ru_datetime_now(_dt(2026, 11, 28, 18, 40)))

        with tempfile.TemporaryDirectory() as tmpdir:
            bot = TelegramRemoteBot(downloads_dir=Path(tmpdir))
            with (
                patch("friday.tools.telegram_bot.get_telegram_bot_owner_id", return_value=777),
                patch.object(bot, "_schedule_process_exit") as m_exit,
            ):
                rep = bot.handle_message({"chat": {"id": 777}, "from": {"id": 777}, "text": "/stop_friday"})
                self.assertIn("выключаю пятницу", (rep or "").lower())
                m_exit.assert_called_once()

    def test_call_hangup_false_positives_norm_routing_streaming_and_relay_chunks(self) -> None:
        import asyncio as _asyncio
        import base64 as _base64
        import struct as _struct
        import numpy as _np
        from friday.core.agent import FridayAgent
        from friday.tools.tg_call import _classify_call_special_command, _normalize_call_pcm_16k
        from friday.voice.speaker import TarsSpeaker
        from vps_call_relay.relay_server import VpsCallRelay

        self.assertEqual(_classify_call_special_command("Пока никакой."), "")
        self.assertEqual(_classify_call_special_command("Пока не знаю."), "")
        self.assertEqual(_classify_call_special_command("Пока что всё спокойно"), "")
        self.assertEqual(_classify_call_special_command("Ладно, пока"), "hangup")
        self.assertEqual(_classify_call_special_command("Пока!"), "hangup")
        self.assertEqual(_classify_call_special_command("Всё, пока-пока."), "hangup")

        self.assertEqual(_normalize_call_pcm_16k(b""), b"")
        silence = _struct.pack("<160h", *([0] * 160))
        norm_sil = _np.frombuffer(_normalize_call_pcm_16k(silence), dtype=_np.int16)
        self.assertEqual(int(_np.max(_np.abs(norm_sil))), 0)

        quiet = _struct.pack("<200h", *([400 if i % 2 == 0 else -400 for i in range(200)]))
        norm_q = _np.frombuffer(_normalize_call_pcm_16k(quiet), dtype=_np.int16)
        self.assertGreater(int(_np.max(_np.abs(norm_q))), 2500)

        self.assertFalse(FridayAgent._is_call_tool_command("Как у тебя дела?"))
        self.assertFalse(FridayAgent._is_call_tool_command("Пока никакой движухи нет, просто болтаю."))
        self.assertTrue(FridayAgent._is_call_tool_command("Включи музыку в Spotify"))
        self.assertTrue(FridayAgent._is_call_tool_command("Прочитай кто писал в телеграм"))
        self.assertTrue(FridayAgent._is_call_tool_command("Поставь таймер на 5 минут"))

        relay = VpsCallRelay(api_id=1, api_hash="x", token="t", allowed_callers=set())
        relay._in_call = True
        chunk_b64 = _base64.b64encode(b"\x01\x02" * 480).decode("ascii")

        async def _run_relay() -> None:
            await relay.handle_ws_message(
                {"type": "speak_chunk", "utterance_id": "u1", "pcm_48k_b64": chunk_b64, "final": False}
            )
            self.assertEqual(len(relay._out_segments), 1)
            self.assertFalse(relay._out_segments[0][2])
            self.assertEqual(len(relay._out_segments[0][1]), 960)
            await relay.handle_ws_message(
                {"type": "speak_chunk", "utterance_id": "u1", "pcm_48k_b64": chunk_b64, "final": True}
            )
            self.assertEqual(len(relay._out_segments), 1)
            self.assertTrue(relay._out_segments[0][2])
            self.assertEqual(len(relay._out_segments[0][1]), 1920)
            await relay.handle_ws_message({"type": "speak_cancel"})
            self.assertEqual(len(relay._out_segments), 0)

        _asyncio.run(_run_relay())

        sp = TarsSpeaker()
        fake_pcm = _struct.pack("<12000h", *([600 if i % 2 == 0 else -600 for i in range(12000)]))
        with (
            patch("friday.voice.speaker.get_tts_engine", return_value="edge"),
            patch("friday.voice.speaker._load_wav", return_value=None),
            patch.object(sp, "synthesize_pcm_24k", return_value=fake_pcm),
        ):
            parts = list(sp.stream_pcm_24k("Привет, Саня!", apply_fx=False))
            self.assertGreaterEqual(len(parts), 2)
            self.assertEqual(sum(len(p) for p in parts), len(fake_pcm))

    def test_enforce_female_first_person_and_call_farewell_and_currency(self) -> None:
        from friday.core.agent import FridayAgent, _enforce_female_first_person
        from friday.tools.tg_call import _classify_call_special_command

        self.assertEqual(
            _enforce_female_first_person("А, понял, извини. Пока, Саш!"),
            "А, поняла, извини. Пока, Саш!",
        )
        self.assertEqual(_enforce_female_first_person("Я уже сделал."), "Я уже сделала.")
        self.assertEqual(
            _enforce_female_first_person("Я тебя понял, а потом сам проверил."),
            "Я тебя поняла, а потом сам проверил.",
        )
        self.assertEqual(
            _enforce_female_first_person("Я сам разберусь, я готов и рад помочь."),
            "Я сама разберусь, я готова и рада помочь.",
        )
        self.assertEqual(_enforce_female_first_person("Ой, не понял, повтори."), "Ой, не поняла, повтори.")
        self.assertEqual(_enforce_female_first_person("Ошибся, сорян!"), "Ошиблась, сорян!")
        self.assertEqual(_enforce_female_first_person("Я запутался."), "Я запуталась.")

        # Negative cases: questions or 2nd/3rd person must remain unchanged
        for keep in (
            "Понял?",
            "Ты понял, о чём я?",
            "Ты уже за компом сел?",
            "Он сказал, что готов.",
            "Саша сделал красиво.",
        ):
            self.assertEqual(_enforce_female_first_person(keep), keep)

        self.assertTrue(FridayAgent._is_call_tool_command("Какой курс доллара?"))
        self.assertEqual(_classify_call_special_command("О, ну ладно, ладно, давай, пока"), "hangup")
        self.assertEqual(_classify_call_special_command("Я говорю, давай, пока"), "hangup")
        self.assertEqual(_classify_call_special_command("Пока никакой."), "")

    def test_guardian_site_recipes_self_learning_healing_and_open_series_route(self) -> None:
        import json as _json
        import friday.tools.site_recipes as sr

        with tempfile.TemporaryDirectory() as tmpdir:
            rec_path = Path(tmpdir) / "site_recipes.json"
            wp_path = Path(tmpdir) / "watch_progress.json"
            home_page = {
                "url": "https://v17.fanfilm4k.media/",
                "title": "FanFilm4K",
                "total_elements": 12,
                "iframes_count": 0,
                "videos": [],
                "elements_text": '[0:1] input "Поиск по сайту..." (text)',
            }
            search_page = {
                "url": "https://v17.fanfilm4k.media/index.php?do=search",
                "title": "Поиск",
                "total_elements": 15,
                "iframes_count": 0,
                "videos": [],
                "elements_text": '[0:1] input "Поиск..." (text)\n[0:5] a "Игра престолов (2011)" (https://v17.fanfilm4k.media/3317-igra-prestolov-4k-uhd.html)',
            }
            item_page = {
                "url": "https://v17.fanfilm4k.media/3317-igra-prestolov-4k-uhd.html",
                "title": "Игра престолов смотреть онлайн в 4K UHD",
                "total_elements": 24,
                "iframes_count": 1,
                "videos": [{"frame_id": 1, "paused": False, "has_src": True}],
                "elements_text": '[1:1] button "Сезон 2" (player-season)',
            }
            dead_page = {
                "url": "https://v17.fanfilm4k.media/dead-link.html",
                "title": "404 — Страница не найдена",
                "total_elements": 2,
                "iframes_count": 0,
                "videos": [],
                "elements_text": "",
            }

            with (
                patch.object(sr, "_RECIPES_PATH", rec_path),
                patch.object(sr, "WATCH_PROGRESS_PATH", wp_path),
                patch.object(sr, "_can_reuse_open_item_tab", return_value=None),
                patch.object(sr, "browser_open_url") as m_open,
                patch.object(sr, "browser_type", return_value={"status": "ok", "css_selector": "#story", "page": search_page}) as m_type,
                patch.object(sr, "browser_click", return_value={"status": "ok", "page": item_page}) as m_click,
                patch.object(sr, "_select_season_and_episode", return_value={"status": "ok", "page": item_page, "method": "iframe_url_params", "player_host": "stravers.live"}),
                patch.object(sr, "browser_video", return_value={"status": "ok", "found": True, "paused": False, "has_src": True, "fullscreen": False, "play_triggered": "cdp_play_overlay"}),
                patch.object(sr, "browser_run_selector", return_value={"ok": False, "reason": "selector_not_found"}) as m_run_sel,
            ):
                # 1. Cold run: searches, learns search_selector + item URL + player profile
                m_open.return_value = {"status": "opened", "tab_id": 10, "page": home_page}
                res1 = sr.run_site_media_recipe("https://v17.fanfilm4k.media/", query="игра престолов", season=2, episode=3)
                self.assertEqual(res1["status"], "ok")
                self.assertFalse(res1["cached_hit"])
                m_type.assert_called_once()
                m_click.assert_called_once()

                saved = _json.loads(rec_path.read_text(encoding="utf-8"))["fanfilm4k.media"]
                self.assertEqual(saved["search_selector"], "#story")
                self.assertEqual(saved["items"]["игра престолов"]["url"], "https://v17.fanfilm4k.media/3317-igra-prestolov-4k-uhd.html")
                self.assertEqual(saved["player"]["host"], "stravers.live")
                self.assertEqual(saved["player"]["select_method"], "iframe_url_params")

                # 2. Second run with typo/declension: 1-step instant jump, skips search + click
                m_open.reset_mock()
                m_type.reset_mock()
                m_click.reset_mock()
                m_open.return_value = {"status": "switched_existing", "tab_id": 10, "page": item_page}
                res2 = sr.run_site_media_recipe("https://v17.fanfilm4k.media/", query="игра престолово", season=2, episode=4)
                self.assertEqual(res2["status"], "ok")
                self.assertTrue(res2["cached_hit"])
                m_open.assert_called_once_with(url="https://v17.fanfilm4k.media/3317-igra-prestolov-4k-uhd.html", scan_after=True)
                m_type.assert_not_called()
                m_click.assert_not_called()

                # 3. Guardian self-healing: cached URL returns 404 & stale search selector misses -> heals & succeeds!
                m_open.reset_mock()
                m_type.reset_mock()
                m_click.reset_mock()
                m_open.side_effect = [
                    {"status": "opened", "tab_id": 10, "page": dead_page},
                    {"status": "opened", "tab_id": 10, "page": home_page},
                ]
                res3 = sr.run_site_media_recipe("https://v17.fanfilm4k.media/", query="игра престолов", autoplay=False)
                self.assertEqual(res3["status"], "ok")
                self.assertTrue(res3["healed"])
                m_run_sel.assert_called_once()
                m_type.assert_called_once()
                m_click.assert_called_once()

        # 4. Fast router: "отрой мне сериал игра престолов" (typo + without episode) routes deterministically
        with (
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(fr, "_pick_saved_media_site_url", return_value="https://v17.fanfilm4k.media/"),
            patch.object(fr, "run_site_media_recipe", return_value={"status": "ok"}) as m_rec,
        ):
            out = fr.try_fast_route("отрой мне сериал игра престолов")
            self.assertEqual(out, "Открыла.")
            m_rec.assert_called_once_with(
                url="https://v17.fanfilm4k.media/",
                query="игра престолов",
                autoplay=False,
                fullscreen=False,
            )

    def test_ayugram_chat_cameo_trigger_whitelist_blockquote_and_antiloop(self) -> None:
        from telethon.extensions import html as _tg_html
        from telethon.tl.types import MessageEntityBlockquote, MessageEntityBold
        from friday.tools.ayugram_bridge import (
            AyuGramBridge,
            extract_chat_cameo_trigger,
            format_cameo_blockquote_html,
        )

        # Positive direct invocations
        positives = [
            "так ведь пятница",
            "Так ведь, Пятница?",
            "Он гонит, так ведь пятница?",
            "Пятница, рассуди нас",
            "пятница подтверди",
            "Пятница кто прав?",
            "Я же говорил, Пятница",
            "Скажи, Пятница, это норм?",
            "@пятница проверь",
        ]
        for msg in positives:
            ok, extracted = extract_chat_cameo_trigger(msg, assistant_name="Пятница")
            self.assertTrue(ok, f"Expected positive cameo match for: {msg!r}")
            self.assertEqual(extracted, msg.strip())

        # Negative weekday / bot-self-reply rejections
        negatives = [
            "Давай в пятницу увидимся",
            "До пятницы!",
            "Сегодня пятница ура",
            "Ура, пятница!",
            "Наконец-то, пятница",
            "Пятница 13-е",
            "Пятница вечер, идём гулять",
            "Чёрная пятница началась",
            "По пятницам я в зале",
            "Пятница:\nДа, всё так!",
        ]
        for msg in negatives:
            ok, _ = extract_chat_cameo_trigger(msg, assistant_name="Пятница")
            self.assertFalse(ok, f"Expected negative cameo rejection for: {msg!r}")

        # Whitelist contact matching (empty -> False; @username, name, user ID, negative group ID -> True)
        self.assertFalse(AyuGramBridge._match_vip("Артём", "artem_dev", [], sender_id=123456))
        wl = ["@artem_dev", "Дэн", "99887766", "-1001234567890"]
        self.assertTrue(AyuGramBridge._match_vip("Артём", "artem_dev", wl, sender_id=111))
        self.assertTrue(AyuGramBridge._match_vip("Дэн Кузнецов", "den_k", wl, sender_id=222))
        self.assertTrue(AyuGramBridge._match_vip("Аноним", "", wl, sender_id=99887766))
        self.assertTrue(AyuGramBridge._match_vip("Флудилка", "", wl, sender_id=-1001234567890))
        self.assertFalse(AyuGramBridge._match_vip("Начальник", "boss_work", wl, sender_id=555555))

        # Native Telegram blockquote HTML formatting & escaping + anti-prefix strip
        html_out = format_cameo_blockquote_html("Пятница: > Да <так> и & есть!", assistant_name="Пятница")
        self.assertTrue(html_out.startswith("<blockquote><b>Пятница:</b>\n"))
        self.assertIn("&lt;так&gt; и &amp; есть!", html_out)
        parsed_text, entities = _tg_html.parse(html_out)
        self.assertEqual(parsed_text, "Пятница:\nДа <так> и & есть!")
        self.assertTrue(any(isinstance(e, MessageEntityBlockquote) for e in entities))
        self.assertTrue(any(isinstance(e, MessageEntityBold) for e in entities))

        # Anti-loop tracking clears cleanly
        br = AyuGramBridge()
        br._cameo_in_flight.add(("личный", 999))
        br.clear_cameo_in_flight("личный", 999)
        self.assertNotIn(("личный", 999), br._cameo_in_flight)

    def test_cameo_privacy_no_profile_leak_and_real_web_search(self) -> None:
        import threading
        from google.genai import types as _gtypes
        import friday.core.agent as agent_mod
        from friday.core.groq_client import _COMPACT_TOOL_DOCS

        # 1. Main agent & Groq must route model/AI queries to tools and advertise web_search
        self.assertFalse(FridayAgent._is_pure_knowledge_or_chat_query("что такое модель неон?"))
        self.assertIn("web_search", _COMPACT_TOOL_DOCS["browser"])

        ag = FridayAgent.__new__(FridayAgent)
        ag._client = object()
        ag._lock = threading.Lock()
        captured_configs: list[_gtypes.GenerateContentConfig] = []

        class _FakeResp:
            text = "Модель Gemini 4 Neon — свежий быстрый релиз от Google."

        def _fake_gen(config, prefer_smart=False, contents=None):
            captured_configs.append(config)
            return _FakeResp()

        ag._generate_with_fallback = _fake_gen  # type: ignore[method-assign]
        with (
            patch.object(agent_mod, "load_profile_md", side_effect=AssertionError("profile.md must not leak into cameo")),
            patch.object(agent_mod, "format_memories_for_prompt", side_effect=AssertionError("memory.db must not leak into cameo")),
        ):
            out = ag.generate_cameo_reply(
                peer_name="Trauma",
                trigger_text="Пятница, что скажешь про модель Neon?",
                recent_messages=[{"from": "Trauma", "text": "Попробуй новую модель", "out": False}],
            )
        self.assertIn("Neon", out)
        self.assertEqual(len(captured_configs), 1)
        tools = captured_configs[0].tools or []
        self.assertTrue(any(getattr(t, "google_search", None) is not None for t in tools))
        sys_txt = str(captured_configs[0].system_instruction or "")
        self.assertIn("иди работай", sys_txt)
        self.assertIn("прокси", sys_txt)

        # 2. Groq / non-grounding fallback uses silent_web_search and passes real snippets
        ag._client = None
        seen_prompts: list[str] = []

        def _fake_groq(user_prompt: str, sys_prompt: str) -> str:
            seen_prompts.append(user_prompt)
            return "По свежему поиску Gemini 4 Neon вышла в ноябре 2026."

        ag._try_groq_text_fallback = _fake_groq  # type: ignore[method-assign]
        fake_search = {
            "status": "ok",
            "results": [
                {"title": "Google представила Gemini 4 Neon", "snippet": "Обошла конкурентов в тестах", "published": "Nov 2026"}
            ],
        }
        with patch.object(agent_mod, "silent_web_search", return_value=fake_search) as m_ws:
            out2 = ag.generate_cameo_reply(
                peer_name="Dreadly",
                trigger_text="Пятница, как тебе модель Neon? погугли",
                recent_messages=[],
            )
        m_ws.assert_called_once()
        self.assertEqual(len(seen_prompts), 1)
        self.assertIn("Google представила Gemini 4 Neon", seen_prompts[0])
        self.assertIn("Gemini 4 Neon", out2)

    def test_web_panel_modular_static_serving(self) -> None:
        import urllib.error
        import urllib.request
        from friday.ui.tray import create_friday_icon
        from friday.ui.web_panel import WebControlPanel, _STATIC_DIR

        icon_img = create_friday_icon(64)
        self.assertEqual(icon_img.size, (64, 64))
        self.assertFalse((_STATIC_DIR / "panel_legacy.html").exists())
        for rel in (
            "favicon.svg",
            "css/tokens.css",
            "css/layout.css",
            "css/components.css",
            "css/sections.css",
            "js/api.js",
            "js/nav.js",
            "js/state.js",
            "js/live.js",
            "js/voice.js",
            "js/brain.js",
            "js/memory.js",
            "js/profile.js",
            "js/telegram.js",
            "js/apps.js",
            "js/mcp.js",
            "js/health.js",
            "js/app.js",
        ):
            self.assertTrue((_STATIC_DIR / rel).is_file(), f"Missing static module: {rel}")

        panel = WebControlPanel(port=0)
        panel.start()
        self.assertIsNotNone(panel._server)
        actual_port = panel._server.server_address[1]
        base = f"http://127.0.0.1:{actual_port}"
        try:
            with urllib.request.urlopen(f"{base}/", timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertIn("text/html", r.headers.get("Content-Type", ""))
                html_root = r.read().decode("utf-8")
                self.assertIn('/static/js/app.js', html_root)
                self.assertIn('id="tab-telegram"', html_root)

            with self.assertRaises(urllib.error.HTTPError) as leg_ctx:
                urllib.request.urlopen(f"{base}/legacy", timeout=5)
            self.assertEqual(leg_ctx.exception.code, 404)

            with urllib.request.urlopen(f"{base}/static/css/tokens.css", timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertIn("text/css", r.headers.get("Content-Type", ""))

            with urllib.request.urlopen(f"{base}/static/js/app.js", timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertIn("javascript", r.headers.get("Content-Type", ""))

            with urllib.request.urlopen(f"{base}/static/favicon.svg", timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertIn("image/svg+xml", r.headers.get("Content-Type", ""))

            with urllib.request.urlopen(f"{base}/favicon.ico", timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertIn("image/x-icon", r.headers.get("Content-Type", ""))
                self.assertGreater(len(r.read()), 100)

            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"{base}/static/../../.env", timeout=5)
            self.assertIn(ctx.exception.code, (403, 404))
        finally:
            panel.stop()

    def test_hydrogen_smart_routing_thinking_budget_and_fallback(self) -> None:
        import os
        from google.genai import types as _gtypes
        import friday.config as cfg_mod

        self.assertEqual(cfg_mod.SMART_MODELS[0], "gemini-4-hydrogen")
        self.assertIn("gemini-4-hydrogen", cfg_mod.FALLBACK_MODELS)

        prev_model = os.environ.get("GEMINI_MODEL")
        try:
            with patch.object(cfg_mod, "load_config", return_value=None):
                os.environ["GEMINI_MODEL"] = "gemini-4-hydrogen"
                self.assertEqual(cfg_mod.get_model_name(), "gemini-4-hydrogen")
        finally:
            if prev_model is None:
                os.environ.pop("GEMINI_MODEL", None)
            else:
                os.environ["GEMINI_MODEL"] = prev_model

        # _config_for_model applies thinking_budget=0 only to gemini-4-* without mutating original config
        base_cfg = _gtypes.GenerateContentConfig(temperature=0.2)
        h_cfg = FridayAgent._config_for_model(base_cfg, "gemini-4-hydrogen")
        lite_cfg = FridayAgent._config_for_model(base_cfg, "gemini-3.5-flash-lite")
        self.assertIsNone(base_cfg.thinking_config)
        self.assertIsNotNone(h_cfg.thinking_config)
        self.assertEqual(h_cfg.thinking_config.thinking_budget, 0)
        self.assertIsNone(lite_cfg.thinking_config)

        # Long multi-action command stays fast; analytical/discussion queries go smart
        long_cmd = (
            "Пятница, закрой спотифай, напиши вячеславу что не получится увидеться "
            "и отправь сообщение, и открой мне игру престолов 4 сезон 3 серию 25 минута"
        )
        self.assertEqual(FridayAgent._select_route_tier(long_cmd), "fast")
        self.assertEqual(FridayAgent._select_route_tier("разберись почему падает скрипт"), "smart")

        # 429 RESOURCE_EXHAUSTED on gemini-4-hydrogen across all keys falls back to flash-lite cleanly
        ag = FridayAgent.__new__(FridayAgent)
        ag.model = "gemini-3.5-flash-lite"
        ag.last_used_model = ag.model
        ag._api_keys = ["key-1", "key-2"]
        ag._active_key_idx = 0
        ag._exhausted_models = set()
        ag._exhausted_by_key = {0: set(), 1: set()}
        ag._dead_models = set()
        ag._slow_models = {}
        ag._rebuild_clients = lambda: None  # type: ignore[method-assign]

        calls: list[tuple[str, Any]] = []

        class _FakeModels:
            def generate_content(self, model, contents, config):
                calls.append((model, getattr(config, "thinking_config", None)))
                if model == "gemini-4-hydrogen":
                    raise RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded")

                class _Resp:
                    text = "Откат сработал"

                return _Resp()

        class _FakeClient:
            models = _FakeModels()

        ag._create_client = lambda _k: _FakeClient()  # type: ignore[method-assign]
        ag._client = _FakeClient()
        resp = ag._generate_with_fallback(
            config=base_cfg,
            prefer_smart=True,
            contents=[_gtypes.Content(role="user", parts=[_gtypes.Part.from_text(text="тест")])],
        )
        self.assertEqual(resp.text, "Откат сработал")
        self.assertEqual(calls[0][0], "gemini-4-hydrogen")
        self.assertEqual(calls[0][1].thinking_budget, 0)
        self.assertEqual(calls[1][0], "gemini-4-hydrogen")
        self.assertEqual(calls[2][0], "gemini-3.5-flash-lite")
        self.assertIsNone(calls[2][1])

    def test_goodnight_preset_closes_apps_replies_and_schedules_shutdown(self) -> None:
        import tempfile
        from pathlib import Path
        import friday.core.routines as routines_mod
        from friday.core.fast_router import try_fast_route
        import friday.tools.pc_controls as pc_mod
        import friday.tools.windows_manager as wm_mod

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_file = Path(tmpdir) / "routines.json"
            with (
                patch.object(routines_mod, "ROUTINES_FILE", tmp_file),
                patch.object(wm_mod, "close_all_windows", return_value={"status": "ok", "closed_count": 2}) as mock_close,
                patch.object(pc_mod, "shutdown_now_safe", return_value={"status": "ok", "action": "shutdown", "delay_seconds": 8}) as mock_shutdown,
            ):
                reply = try_fast_route("спокойной ночи")

            self.assertEqual(reply, "Добрых снов!")
            mock_close.assert_called_once()
            mock_shutdown.assert_called_once_with(delay_sec=8)

            with patch.object(routines_mod, "ROUTINES_FILE", tmp_file):
                saved = routines_mod.save_user_routine(
                    "тест",
                    '[{"action":"say","target":"Погнали!"}]',
                    triggers_csv="тестовый режим",
                    reply="Готово!",
                )
                self.assertEqual(saved["status"], "saved")
                self.assertEqual(saved["reply"], "Готово!")
                loaded = routines_mod.load_presets()
                self.assertEqual(loaded["тест"]["reply"], "Готово!")
                # reply=None preserves existing reply
                saved2 = routines_mod.save_user_routine(
                    "тест",
                    '[{"action":"wait","seconds":0.1}]',
                    reply=None,
                )
                self.assertEqual(saved2["reply"], "Готово!")

    def test_gigaam_stt_provider_routing_and_wav_transcription(self) -> None:
        import io
        import os
        import wave
        import numpy as np
        import friday.config as cfg_mod
        import friday.core.agent as agent_mod
        import friday.voice.gigaam_stt as ga_mod

        prev_stt = os.environ.get("FRIDAY_STT_PROVIDER")
        try:
            with patch.object(cfg_mod, "load_config", return_value=None):
                os.environ["FRIDAY_STT_PROVIDER"] = "gigaam"
                self.assertEqual(cfg_mod.get_stt_provider(), "gigaam")
                self.assertFalse(FridayAgent._prefer_groq_stt())
                self.assertFalse(FridayAgent._prefer_deepgram_stt())
        finally:
            if prev_stt is None:
                os.environ.pop("FRIDAY_STT_PROVIDER", None)
            else:
                os.environ["FRIDAY_STT_PROVIDER"] = prev_stt

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes((np.zeros(3200, dtype=np.int16)).tobytes())
        wav_bytes = buf.getvalue()

        samples = ga_mod._decode_wav_to_16k_float32(wav_bytes)
        self.assertIsNotNone(samples)
        self.assertEqual(len(samples), 3200)

        ag = FridayAgent.__new__(FridayAgent)
        ag._voice_client = None
        ag._client = None
        with (
            patch.object(agent_mod, "get_stt_provider", return_value="gigaam"),
            patch.object(agent_mod, "is_gigaam_installed", return_value=True),
            patch.object(agent_mod, "gigaam_transcribe_wav", return_value="Пятница, открой браузер") as mock_ga,
        ):
            self.assertTrue(ag._prefer_gigaam_stt())
            out = ag.transcribe_audio(wav_bytes)
            mock_ga.assert_called_once()
            self.assertEqual(out, "открой браузер")

    def test_combined_datetime_fast_route_and_direct_chat_has_now(self) -> None:
        import threading
        from datetime import datetime
        from friday.core.fast_router import _answer_local_time_date

        fake_now = datetime(2026, 11, 29, 12, 50)
        res = _answer_local_time_date("а какое число сегодня и время сколько", now_dt=fake_now)
        self.assertEqual(res, "Сегодня воскресенье, 29 ноября 2026 года, сейчас 12:50.")

        ag = FridayAgent.__new__(FridayAgent)
        ag.model = "gemini-3.5-flash-lite"
        ag.last_used_model = ag.model
        ag._discussion_mode = False
        ag._rolling_summary = ""
        ag._lock = threading.Lock()
        ag.history = []

        captured_cfg: list[Any] = []

        class _FakeResp:
            text = "Сейчас день."

        def _fake_gen(config, on_step=None, prefer_smart=False, contents=None):
            captured_cfg.append(config)
            return _FakeResp()

        import friday.core.agent as ag_mod

        ag._client = object()
        ag._generate_with_fallback = _fake_gen  # type: ignore[method-assign]
        with patch.object(ag_mod, "get_llm_provider", return_value="gemini"):
            ans = ag._try_direct_knowledge_answer("как дела, что по времени?")
        self.assertEqual(ans, "Сейчас день.")
        self.assertIn("Текущие дата и время пользователя:", captured_cfg[0].system_instruction)

    def test_streaming_direct_chat_modular_split_and_autostart(self) -> None:
        import threading
        from google.genai import types as _gtypes
        import friday.core.call_chat as call_mod
        import friday.core.stt_pipeline as stt_mod
        import friday.core.telegram_replies as tg_mod
        from friday.tools.autostart import get_autostart_command
        from friday.ui.web_panel import WebControlPanel

        # 1. Verify modular split exports & delegates
        self.assertTrue(callable(tg_mod.generate_cameo_reply))
        self.assertTrue(callable(call_mod.ask_call))
        self.assertTrue(callable(stt_mod.transcribe_audio))
        self.assertIsInstance(WebControlPanel._has_pywebview(), bool)

        # 2. Verify autostart command runs minimized silently without touching registry
        cmd = get_autostart_command()
        self.assertIn("--minimized", cmd)
        self.assertIn("friday.main", cmd)

        # 3. Verify _generate_stream_with_fallback splits chunks into sentences for live TTS
        ag = FridayAgent.__new__(FridayAgent)
        ag.model = "gemini-3.5-flash-lite"
        ag.last_used_model = ag.model
        ag._api_keys = ["k1"]
        ag._active_key_idx = 0
        ag._exhausted_models = set()
        ag._exhausted_by_key = {0: set()}
        ag._dead_models = set()
        ag._slow_models = {}
        ag._cancel_event = threading.Event()
        ag._lock = threading.Lock()

        class _Chunk:
            def __init__(self, text: str) -> None:
                self.text = text

        class _FakeModels:
            def generate_content_stream(self, model, contents, config):
                yield _Chunk("Привет, Саша! ")
                yield _Chunk("Рада тебя слышать сегодня. ")
                yield _Chunk("Чем займёмся?")

        class _FakeClient:
            models = _FakeModels()

        ag._client = _FakeClient()
        emitted: list[str] = []
        full = ag._generate_stream_with_fallback(
            config=_gtypes.GenerateContentConfig(temperature=0.45),
            prefer_smart=False,
            contents=[_gtypes.Content(role="user", parts=[_gtypes.Part.from_text(text="привет")])],
            on_sentence=emitted.append,
        )
        self.assertEqual(full, "Привет, Саша! Рада тебя слышать сегодня. Чем займёмся?")
        self.assertGreaterEqual(len(emitted), 2)
        self.assertEqual(" ".join(emitted), full)

    def test_tts_streaming_toggle_desktop_icon_and_new_modules(self) -> None:
        import os
        import friday.config as cfg_mod
        import friday.core.groq_runner as groq_run_mod
        import friday.core.text_utils as tu_mod
        import friday.voice.tts_dsp as dsp_mod
        from friday.ui.desktop_window import _EDGE_HT, _WindowApi, _ensure_icon_file

        # 1. TTS streaming user toggle
        prev_val = os.environ.get("FRIDAY_TTS_STREAMING")
        try:
            with patch.object(cfg_mod, "load_config", return_value=None):
                os.environ.pop("FRIDAY_TTS_STREAMING", None)
                self.assertTrue(cfg_mod.is_tts_streaming_enabled())
                os.environ["FRIDAY_TTS_STREAMING"] = "off"
                self.assertFalse(cfg_mod.is_tts_streaming_enabled())
                os.environ["FRIDAY_TTS_STREAMING"] = "on"
                self.assertTrue(cfg_mod.is_tts_streaming_enabled())
        finally:
            if prev_val is None:
                os.environ.pop("FRIDAY_TTS_STREAMING", None)
            else:
                os.environ["FRIDAY_TTS_STREAMING"] = prev_val

        # 2. Native frameless resize edges & Friday .ico generation
        self.assertEqual(set(_EDGE_HT.keys()), {"n", "s", "e", "w", "ne", "nw", "se", "sw"})
        api = _WindowApi()
        api.minimize()
        api.toggle_maximize()
        api.close()
        api.start_resize("se")

        ico = _ensure_icon_file()
        self.assertTrue(ico.is_file())
        hdr = ico.read_bytes()[:4]
        self.assertEqual(hdr, b"\x00\x00\x01\x00")

        # 3. Cleanly extracted modules export expected symbols
        self.assertTrue(callable(tu_mod._enforce_female_first_person))
        self.assertTrue(callable(groq_run_mod.run_groq_tool_loop))
        self.assertTrue(callable(dsp_mod._time_stretch_pcm))

    def test_dynamic_user_name_and_modular_helper_splits(self) -> None:
        import friday.core.fast_helpers as fh_mod
        import friday.core.memory as mem_mod
        import friday.core.routines as rt_mod
        import friday.tools.ayugram_utils as agu_mod
        import friday.voice.audio_utils as au_mod

        with patch.object(mem_mod, "load_profile_md", return_value="- Имя: Александр (обращайся только «Саша»)"):
            self.assertEqual(mem_mod.get_user_name(), "Саша")
        with patch.object(mem_mod, "load_profile_md", return_value="- Имя: Дмитрий"):
            self.assertEqual(mem_mod.get_user_name(), "Дмитрий")
        with patch.object(mem_mod, "load_profile_md", return_value=""):
            self.assertEqual(mem_mod.get_user_name(), "")
            self.assertEqual(mem_mod.get_user_name(default="пользователь"), "пользователь")

        self.assertEqual(rt_mod._DEFAULT_PRESETS["спать"]["reply"], "Добрых снов!")

        # Re-exports stay identical across the 3 split modules
        self.assertIs(fr.normalize_stt_terms, fh_mod.normalize_stt_terms)
        self.assertIs(fr._answer_local_time_date, fh_mod._answer_local_time_date)
        self.assertIs(fr._eval_local_russian_math, fh_mod._eval_local_russian_math)

        self.assertIs(vl_mod.should_open_dialog_window, au_mod.should_open_dialog_window)
        self.assertIs(vl_mod._StreamingAGC, au_mod._StreamingAGC)
        self.assertIs(vl_mod._play_chime_async, au_mod._play_chime_async)
        self.assertIs(vl_mod._downsample_to_16k, au_mod._downsample_to_16k)

        self.assertIs(ab_mod.extract_chat_cameo_trigger, agu_mod.extract_chat_cameo_trigger)
        self.assertIs(ab_mod.format_cameo_blockquote_html, agu_mod.format_cameo_blockquote_html)
        self.assertIs(ab_mod._detect_desktop_ayugram_window, agu_mod._detect_desktop_ayugram_window)
        self.assertIs(ab_mod._parse_telethon_proxy, agu_mod._parse_telethon_proxy)

    def test_hybrid_should_use_groq_only_for_pc_actions(self) -> None:
        import friday.core.groq_runner as gr_mod
        from friday.core.agent import FridayAgent

        ag = FridayAgent()
        with (
            patch.object(gr_mod, "get_groq_api_key", return_value="gsk_test"),
            patch.object(gr_mod, "get_llm_provider", return_value="hybrid"),
        ):
            for chat_q in (
                "какая ты модель?",
                "как у тебя дела",
                "всмысле квин от алибаба лол",
                "напиши маме в телеграм",
                "объясни как работает DNS",
            ):
                self.assertFalse(ag._should_use_groq(chat_q), f"Expected Gemini for: {chat_q}")

            for pc_cmd in (
                "закрой все вкладки с магазинами кроме озона",
                "найди в загрузках тот пдфник за вчера и открой его",
                "приглуши звук только в дискорде и сверни его",
            ):
                self.assertTrue(ag._should_use_groq(pc_cmd), f"Expected Groq for: {pc_cmd}")

        with (
            patch.object(gr_mod, "get_groq_api_key", return_value="gsk_test"),
            patch.object(gr_mod, "get_llm_provider", return_value="gemini"),
        ):
            self.assertFalse(ag._should_use_groq("закрой все вкладки"))

        with (
            patch.object(gr_mod, "get_groq_api_key", return_value="gsk_test"),
            patch.object(gr_mod, "get_llm_provider", return_value="groq"),
        ):
            self.assertTrue(ag._should_use_groq("какая ты модель?"))

    def test_fast_chat_5s_timeout_rotates_api_key_before_fallback(self) -> None:
        from types import SimpleNamespace
        from google.genai import types
        from friday.core.agent import FridayAgent

        ag = FridayAgent()
        self.assertTrue(ag._is_timeout_error(TimeoutError("read timed out")))

        ag._api_keys = ["key_1", "key_2"]
        ag._active_key_idx = 0
        ag._api_key = "key_1"
        ag._exhausted_by_key = {0: set(), 1: set()}
        ag._exhausted_models = ag._exhausted_by_key[0]

        def _make_fake_client(key_name: str):
            def _gen(**kwargs):
                if key_name == "key_1":
                    raise TimeoutError("timed out")
                return SimpleNamespace(text="Готово со второго ключа!")

            return SimpleNamespace(models=SimpleNamespace(generate_content=_gen))

        ag._client = _make_fake_client("key_1")
        steps: list[tuple[str, dict]] = []

        with patch.object(ag, "_create_client", side_effect=_make_fake_client):
            resp = ag._generate_with_fallback(
                config=types.GenerateContentConfig(temperature=0.45),
                on_step=lambda name, args, res, ms: steps.append((name, dict(args))),
            )

        self.assertEqual(resp.text, "Готово со второго ключа!")
        self.assertEqual(ag._active_key_idx, 1)
        self.assertNotIn(ag.model, ag._exhausted_by_key[0])
        self.assertTrue(
            any(n == "key_rotate" and a.get("reason") == "timeout" for n, a in steps)
        )

        # Fast chat uses 10000 ms timeout (Gemini API min allowed deadline is 10s); smart mode leaves default 12s
        captured_cfgs: list[types.GenerateContentConfig] = []

        def _capture_gen(**kwargs):
            captured_cfgs.append(kwargs["config"])
            return SimpleNamespace(text="Ок.")

        import friday.core.agent as ag_mod

        with (
            patch.object(ag_mod, "get_llm_provider", return_value="gemini"),
            patch.object(ag, "_generate_with_fallback", side_effect=_capture_gen),
        ):
            ag._discussion_mode = False
            ag._try_direct_knowledge_answer("привет как дела")
            ag._discussion_mode = True
            ag._try_direct_knowledge_answer("привет как дела")

        self.assertEqual(len(captured_cfgs), 2)
        self.assertIsNotNone(captured_cfgs[0].http_options)
        self.assertEqual(captured_cfgs[0].http_options.timeout, 10000)
        self.assertIsNone(captured_cfgs[1].http_options)

    def test_wake_pause_tolerance_groq_no_fake_done_and_open_app_vklyuchi(self) -> None:
        import friday.core.fast_helpers as fh_mod
        import friday.core.groq_runner as gr_mod
        import friday.voice.audio_utils as au_mod
        from friday.core.agent import FridayAgent

        # 1. Adaptive pause cutoffs give user room to think without cutting off
        self.assertEqual(au_mod._compute_silence_cutoff(15, ["привет", "дела"]), 12)
        self.assertEqual(au_mod._compute_silence_cutoff(15, ["открой", "и"]), 20)
        self.assertEqual(au_mod._compute_silence_cutoff(4, ["пауза"]), 7)

        # 2. Groq must NOT fabricate 'Готово.' when zero tools were executed
        ag = FridayAgent()
        with patch.object(
            gr_mod,
            "groq_chat_completion",
            return_value={"ok": True, "content": "", "tool_calls": [], "model": "test"},
        ):
            self.assertIsNone(
                gr_mod.run_groq_tool_loop(ag, "включи antigravity", "sys", on_step=None, steps_limit=3)
            )
        with patch.object(
            gr_mod,
            "groq_chat_completion",
            return_value={"ok": True, "content": "Готово.", "tool_calls": [], "model": "test"},
        ):
            self.assertIsNone(
                gr_mod.run_groq_tool_loop(ag, "включи antigravity", "sys", on_step=None, steps_limit=3)
            )

        # 3. _OPEN_APP_RE handles 'включи <app>' locally in fast_router
        m = fh_mod._OPEN_APP_RE.match("включи antigravity")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "antigravity")

    def test_ui_appearance_config_fixed_titlebar_and_island_preview(self) -> None:
        from pathlib import Path
        import friday.config as cfg_mod
        from friday.ui.island import DynamicIsland

        # 1. Config validation & normalization without mutating real .env
        with (
            patch.object(cfg_mod, "load_config", return_value=None),
            patch.object(cfg_mod, "_upsert_env_var") as m_upsert,
            patch.dict("os.environ", {"FRIDAY_UI_APPEARANCE": ""}, clear=False),
        ):
            def _fake_upsert(k: str, v: str) -> None:
                import os
                os.environ[k] = v

            m_upsert.side_effect = _fake_upsert
            defaults = cfg_mod.get_ui_appearance()
            self.assertEqual(defaults["theme"], "obsidian")
            self.assertEqual(defaults["glass"], 72)

            saved = cfg_mod.save_ui_appearance(
                {
                    "theme": "oled",
                    "accent": "#38BDF8",
                    "glass": 150,
                    "glow": -5,
                    "island_style": "neon",
                    "island_opacity": 40,
                    "island_scale": 120,
                    "island_position": "bottom",
                }
            )
            self.assertEqual(saved["theme"], "oled")
            self.assertEqual(saved["accent"], "#38bdf8")
            self.assertEqual(saved["glass"], 100)
            self.assertEqual(saved["glow"], 0)
            self.assertEqual(saved["island_style"], "neon")
            self.assertEqual(saved["island_opacity"], 65)
            self.assertEqual(saved["island_scale"], 120)
            self.assertEqual(saved["island_position"], "bottom")

        # 2. Titlebar stays permanently fixed and body never scrolls away
        static_dir = Path("friday/ui/static")
        layout_css = (static_dir / "css" / "layout.css").read_text(encoding="utf-8")
        tokens_css = (static_dir / "css" / "tokens.css").read_text(encoding="utf-8")
        panel_html = (static_dir / "panel.html").read_text(encoding="utf-8")
        self.assertRegex(layout_css, r"\.win-titlebar\s*\{[^}]*position:\s*fixed")
        self.assertRegex(tokens_css, r"html,\s*body\s*\{[^}]*overflow:\s*hidden")
        self.assertIn('id="tab-appearance"', panel_html)
        self.assertIn("https://aistudio.google.com/apikey", panel_html)
        self.assertIn("https://console.groq.com/keys", panel_html)
        self.assertTrue((static_dir / "js" / "appearance.js").is_file())

        # 3. DynamicIsland renders cleanly across all 4 styles
        island = DynamicIsland()
        for style_name in ("glass", "oled", "graphite", "neon"):
            img = island.render_frame_image(
                state="listening",
                lines=["Слушаю тебя..."],
                width=220,
                height=34,
                phase=1.2,
                appearance={"island_style": style_name, "island_accent": "#38bdf8"},
            )
            self.assertGreater(img.width, 0)
            self.assertGreater(img.height, 0)

    def test_gigaam_local_wake_routing_and_one_breath_command(self) -> None:
        import queue
        import threading
        from friday.voice.listener import VoiceListener

        vl = VoiceListener.__new__(VoiceListener)
        vl._wake_words = ("пятница", "пятничка", "friday")
        vl._dg_checking = False
        vl._recording = False
        vl._busy = False
        vl._audio_queue = queue.Queue()
        dispatched: list[str] = []
        opened = [0]
        vl.on_direct_text = dispatched.append
        vl.open_dialog_window = lambda: opened.__setitem__(0, opened[0] + 1)
        vl._verify_owner_voice = lambda src, pcm_override=None: src == "gigaam_wake"
        vl._emit_status = lambda _s: None

        fake_chunk = b"\x01\x00" * 1600

        with (
            patch("friday.voice.listener.get_stt_provider", return_value="gigaam"),
            patch("friday.voice.listener.is_gigaam_installed", return_value=True),
            patch("friday.voice.listener._play_chime_async"),
            patch("friday.voice.listener.has_pending_power_action", return_value=False),
            patch("friday.voice.listener.gigaam_transcribe_wav", return_value="Пятница, включи музыку") as giga_mock,
            patch("friday.voice.listener.deepgram_transcribe_wav") as dg_mock,
        ):
            vl._dispatch_deepgram_wake([fake_chunk, fake_chunk])
            for _ in range(50):
                if not vl._dg_checking and dispatched:
                    break
                threading.Event().wait(0.02)

            self.assertEqual(dispatched, ["включи музыку"])
            self.assertEqual(opened[0], 1)
            giga_mock.assert_called_once()
            dg_mock.assert_not_called()

        with (
            patch("friday.voice.listener.get_stt_provider", return_value="gigaam"),
            patch("friday.voice.listener.is_gigaam_installed", return_value=True),
            patch("friday.voice.listener.has_pending_power_action", return_value=False),
            patch("friday.voice.listener.gigaam_transcribe_wav", return_value="Пятница."),
            patch("friday.voice.listener.deepgram_transcribe_wav") as dg_mock,
        ):
            vl._dispatch_deepgram_wake([fake_chunk, fake_chunk])
            for _ in range(50):
                if not vl._dg_checking and not vl._audio_queue.empty():
                    break
                threading.Event().wait(0.02)

            self.assertEqual(vl._audio_queue.get_nowait(), ("dg_wake", None))
            dg_mock.assert_not_called()

    def test_dialog_window_rearms_after_live_dispatch_and_tracks_duration(self) -> None:
        import time
        from friday.voice.listener import VoiceListener

        vl = VoiceListener.__new__(VoiceListener)
        vl._dialog_until = 0.0
        vl._dialog_window_sec = 0.0
        vl._dialog_speech_streak = 0
        vl._suppress_next_dialog = False
        vl._force_next_dialog = False

        with patch("friday.voice.listener.get_audio_mode", return_value="speakers"):
            self.assertTrue(vl.open_dialog_window(10))
            self.assertEqual(vl._dialog_window_sec, 10.0)
            self.assertGreater(vl._dialog_until, time.monotonic() + 8.0)

            # Follow-up stays open cleanly until explicitly closed
            vl.close_dialog_window()
            self.assertEqual(vl._dialog_until, 0.0)
            self.assertEqual(vl._dialog_window_sec, 0.0)

            # Question replies force dialog window open even after blocked actions
            vl.configure_dialog_followup("открой музыку", "Включила. Что ещё поставить?")
            self.assertTrue(vl._force_next_dialog)
            self.assertTrue(vl.open_dialog_window(10))
            self.assertEqual(vl._dialog_window_sec, 10.0)

    def test_episode_before_season_parsing_in_fast_router(self) -> None:
        calls: list[dict[str, object]] = []

        def _fake_switch(episode=0, season=0, relative=0, from_start=False, fullscreen=False):
            calls.append({"kind": "switch", "episode": episode, "season": season})
            return {"status": "ok"}

        def _fake_recipe(url="", query="", season=0, episode=0, **kwargs):
            calls.append({"kind": "recipe", "query": query, "episode": episode, "season": season})
            return {"status": "ok", "video": {"fullscreen": False, "paused": False}}

        with (
            patch.object(fr, "is_bridge_connected", return_value=True),
            patch.object(fr, "switch_active_tab_episode", side_effect=_fake_switch),
            patch.object(fr, "run_site_media_recipe", side_effect=_fake_recipe),
            patch.object(fr, "_pick_saved_media_site_url", return_value="https://v17.fanfilm4k.media/"),
        ):
            r1 = fr.try_fast_route("включи 3 серию 4 сезона")
            r2 = fr.try_fast_route("включи мне 3-ю серию 4-го сезона")
            r3 = fr.try_fast_route("включи сериал Игра престолов 3 серию 4 сезона")
            r4 = fr.try_fast_route("пятница открой 4 серию 3 сезона во все тяжкие")

        self.assertEqual(r1, "Включила 3 серию.")
        self.assertEqual(r2, "Включила 3 серию.")
        self.assertEqual(r3, "Включила.")
        self.assertEqual(r4, "Включила.")
        self.assertEqual(calls[0], {"kind": "switch", "episode": 3, "season": 4})
        self.assertEqual(calls[1], {"kind": "switch", "episode": 3, "season": 4})
        self.assertEqual(calls[2], {"kind": "recipe", "query": "игра престолов", "episode": 3, "season": 4})
        self.assertEqual(calls[3], {"kind": "recipe", "query": "во все тяжкие", "episode": 4, "season": 3})

    def test_fs_move_copy_aliases_and_zero_llm_pc_mkdir_layout_routes(self) -> None:
        from friday.core.tools_facade import system
        from friday.tools.explorer_fs import fs_copy, fs_move, fs_trash

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir = root / "src"
            # 1. system action aliases (mkdir, write, read, copy, move, status)
            self.assertEqual(system("mkdir", path=str(src_dir))["status"], "ok")
            f1 = src_dir / "note.txt"
            self.assertEqual(system("write", path=str(f1), content="hello friday")["status"], "ok")
            self.assertEqual(system("read", path=str(f1))["content"], "hello friday")

            f2 = root / "copied.txt"
            self.assertEqual(system("copy", path=str(f1), content=str(f2))["status"], "ok")
            self.assertEqual(f2.read_text(encoding="utf-8"), "hello friday")

            self.assertEqual(system("move", path=str(f2), content="renamed.txt")["status"], "ok")
            renamed = root / "renamed.txt"
            self.assertTrue(renamed.is_file())
            self.assertFalse(f2.exists())

            # Safety guard on fs_trash for drive root
            self.assertIn("error", fs_trash("C:\\"))

            # Direct fs_copy / fs_move helper sanity
            self.assertIn("error", fs_copy(str(root / "missing.txt"), str(root / "x.txt")))
            self.assertIn("error", fs_move(str(root / "missing.txt"), str(root / "x.txt")))

            # 2. Zero-LLM fast routes: mkdir, PC CPU/RAM status, and mistyped layout
            mk_reply = fr.try_fast_route(f"Создай папку fast_test в {tmp}")
            self.assertEqual(mk_reply, "Создала папку fast_test.")
            self.assertTrue((root / "fast_test").is_dir())

        with patch.object(fr, "get_pc_status", return_value={"cpu_percent": 14.5, "ram_used_gb": 8.0, "ram_total_gb": 16.0, "ram_percent": 50.0}):
            pc_reply = fr.try_fast_route("какая загрузка процессора и оперативки сейчас?")
            self.assertEqual(pc_reply, "Процессор: 14.5%, свободно 8.0 из 16.0 ГБ ОЗУ.")

        self.assertEqual(fr.try_fast_route("переведи ghbdtn на русский"), "В русской раскладке: привет.")
        self.assertIsNone(fr.try_fast_route("переведи hello на русский"))

    def test_multimodal_chat_images_and_desktop_client_ui(self) -> None:
        from types import SimpleNamespace
        from friday.core.agent import FridayAgent

        ag = FridayAgent(api_key="", persist_history=False)
        ag._client = object()
        captured: dict[str, object] = {}

        def _fake_gen(**kwargs):
            captured["contents"] = kwargs.get("contents")
            return SimpleNamespace(text="На фото тестовый квадрат.")

        with patch.object(ag, "_generate_with_fallback", side_effect=_fake_gen):
            reply = ag.ask("что на фото?", images=[(b"\x89PNG\r\n\x1a\n", "image/png")])

        self.assertEqual(reply, "На фото тестовый квадрат.")
        last_user = captured["contents"][-1]
        self.assertEqual(last_user.parts[0].inline_data.mime_type, "image/png")
        self.assertEqual(last_user.parts[0].inline_data.data, b"\x89PNG\r\n\x1a\n")
        self.assertIn("[Прикреплено фото: 1]", ag.history[-2].parts[0].text)

        panel_html = Path("friday/ui/static/panel.html").read_text(encoding="utf-8")
        self.assertIn('id="chatImageInput"', panel_html)
        self.assertIn('id="chatAttachPreview"', panel_html)
        self.assertIn('id="liveFeed"', panel_html)
        self.assertIn('id="tab-appearance"', panel_html)

    def test_universal_stop_word_variants_and_multistage_cancel(self) -> None:
        import time
        from friday.core import confirm_gate as cg
        from friday.voice.audio_utils import BLOCK_SIZE, STOP_WORDS, is_pure_stop_command

        for cmd in ("стоп", "стой", "отмена", "отмени", "отбой", "хватит", "не надо", "Пятница, стоп", "Пятница, отмена"):
            self.assertTrue(is_pure_stop_command(cmd), cmd)
        for non_stop in ("стоп кадр сделай", "открой настройки", "поставь таймер"):
            self.assertFalse(is_pure_stop_command(non_stop), non_stop)

        # Web-panel / external task active -> Deepgram final "стоп" / "стой" cancels via is_task_active
        web_busy = [True]
        cancelled: list[bool] = []
        vl = VoiceListener(on_utterance=lambda b: None, is_task_active=lambda: web_busy[0])
        with patch.object(vl, "_trigger_cancel", side_effect=lambda: cancelled.append(True)):
            vl._on_dg_live_result("стой", True, False)
            vl._on_dg_live_result("Пятница, отбой", False, True)
        self.assertEqual(cancelled, [True, True])

        # Vosk stop detection works at normal desk-mic RMS (e.g. 110) and finalizes on silence tail
        silence_chunk = b"\x00" * (BLOCK_SIZE * 2)
        feed_seq = [([], ["стоп"]), (["стоп"], [])]
        with patch.object(vl, "_feed_recognizer_words", side_effect=feed_seq):
            self.assertFalse(vl._feed_vosk_stop(silence_chunk, 110, 0.7, 95.0, STOP_WORDS, is_tts_speaking=False))
            # Next silent tail chunk finalizes Vosk match even after voice RMS drops
            self.assertTrue(vl._feed_vosk_stop(silence_chunk, 10, 0.05, 95.0, STOP_WORDS, is_tts_speaking=False))

        # Busy-time local GigaAM stop-burst cancels active task on "стоп"/"стой", ignores chatter
        cancelled.clear()
        vl._busy_stop_checking = False
        with (
            patch("friday.voice.listener.gigaam_transcribe_wav", return_value="Пятница, стоп"),
            patch.object(vl, "_trigger_cancel", side_effect=lambda: cancelled.append(True)),
        ):
            vl._dispatch_busy_stop_check([silence_chunk] * 4)
            for _ in range(30):
                if not vl._busy_stop_checking:
                    break
                time.sleep(0.02)
        self.assertEqual(cancelled, [True])

        # _trigger_cancel cleanly aborts active recording too
        vl._recording = True
        vl._rec_chunks = [silence_chunk]
        vl._trigger_cancel()
        self.assertFalse(vl._recording)
        self.assertEqual(vl._rec_chunks, [])

        # Confirm gate pending request resolves False immediately when cancelled
        with patch.object(cg._GATE, "_ui_callback", side_effect=lambda _r: cg.resolve_confirmation(approved=False)):
            gate_res = cg.request_confirmation("browser_click", "Оплатить?", timeout_sec=5.0)
        self.assertFalse(gate_res["approved"])

    def test_player_agent_hidden_tab_activation_and_dynamic_host(self) -> None:
        import subprocess

        js_path = Path(__file__).resolve().parent.parent / "browser_extension" / "player_agent.js"
        node_script = r'''
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const src = fs.readFileSync(process.argv[1], "utf8");

function makeDomScenario({ mirrorUrl }) {
  let tabActiveKey = "hdplayer";
  let iframeSrc = mirrorUrl;
  let storageCleared = false;

  const isTrailer = (u) => /(?:\/t(?:\?|$)|[?&]trailer=1|youtube\.com\/embed)/i.test(String(u || ""));
  const parseParams = (u) => new URL(u).searchParams;

  const trailerIframe = {
    src: mirrorUrl.replace("/?", "/t?"),
    getAttribute(k) { return k === "src" ? this.src : ""; },
    setAttribute(k, v) { if (k === "src") this.src = v; },
    getBoundingClientRect() { return { width: 0, height: 0 }; },
    closest() { return null; },
    scrollIntoView() {},
  };

  const panel4k = {
    attrs: { "data-tab-content": "4kplayer" },
    getAttribute(k) { return this.attrs[k] || ""; },
    closest() { return null; },
    contains(el) { return el === mainIframe; },
  };

  const btn4k = {
    textContent: "4K ПЛЕЕР",
    click() { tabActiveKey = "4kplayer"; },
  };
  const btnTrailer = {
    textContent: "Трейлер",
    click() { tabActiveKey = "trailer"; },
  };

  const mainIframe = {
    get src() { return iframeSrc; },
    set src(v) { iframeSrc = v; },
    getAttribute(k) { return k === "src" ? iframeSrc : ""; },
    setAttribute(k, v) { if (k === "src") iframeSrc = v; },
    getBoundingClientRect() {
      return tabActiveKey === "4kplayer" ? { width: 800, height: 450 } : { width: 0, height: 0 };
    },
    closest(sel) {
      if (sel.includes("tab-content")) return panel4k;
      if (sel.includes("player")) return {};
      return null;
    },
    scrollIntoView() {},
  };

  const topDoc = {
    querySelectorAll(sel) {
      if (sel === "iframe") return [mainIframe, trailerIframe];
      if (sel === '[data-tab="4kplayer"]') return [btn4k];
      if (sel === '[data-tab="trailer"]') return [btnTrailer];
      return [];
    },
    querySelector() { return null; },
  };

  const runInContext = (fnStr, frameId, args) => {
    const uObj = new URL(frameId === 2 ? iframeSrc : "https://v17.fanfilm4k.media/3317.html");
    const visible = frameId === 0 || (frameId === 2 && tabActiveKey === "4kplayer");
    const fakeSelf = frameId === 0 ? { top: null } : { top: {} };
    if (frameId === 0) fakeSelf.top = fakeSelf;

    const frameDoc =
      frameId === 0
        ? topDoc
        : {
            querySelector(sel) {
              if (frameId === 2 && sel.includes("season")) return { _kind: "season" };
              if (frameId === 2 && sel.includes("episode")) return { _kind: "episode" };
              return null;
            },
            querySelectorAll(sel) {
              if (frameId === 2 && sel.includes("season")) return [];
              return [];
            },
          };

    // Provide minimal DOM for injectedInspectPlayerState inside player frame (frameId=2)
    if (frameId === 2) {
      const sp = parseParams(iframeSrc);
      const curS = Number(sp.get("season") || 3);
      const curE = Number(sp.get("episode") || 4);
      const mkBox = (curVal, total) => ({
        querySelector(sel) {
          if (sel === ".select__drop-item.active") {
            return { getAttribute: (k) => (k === "data-id" ? String(curVal) : ""), textContent: String(curVal) };
          }
          if (sel === ".select__item-text") return { textContent: String(curVal) };
          return null;
        },
        querySelectorAll() {
          const arr = [];
          for (let i = 1; i <= total; i++) {
            arr.push({
              classList: { contains: (c) => i === curVal && c === "active" },
              getAttribute: (k) => (k === "data-id" ? String(i) : ""),
              textContent: String(i),
            });
          }
          return arr;
        },
      });
      const sBox = mkBox(curS, 8);
      const eBox = mkBox(curE, 10);
      frameDoc.querySelector = (sel) => {
        if (sel.includes("season")) return sBox;
        if (sel.includes("episode")) return eBox;
        return null;
      };
    }

    const win = {
      location: { hostname: uObj.hostname, href: uObj.href },
      innerWidth: visible ? 800 : 0,
      innerHeight: visible ? 450 : 0,
      self: fakeSelf,
      top: fakeSelf.top,
      localStorage: { clear() { if (frameId === 2) storageCleared = true; } },
      sessionStorage: { clear() {} },
      getComputedStyle(el) {
        if (el === mainIframe) {
          return { display: tabActiveKey === "4kplayer" ? "block" : "none", visibility: "visible" };
        }
        return { display: "none", visibility: "hidden" };
      },
    };
    const sandbox = {
      window: win,
      document: frameDoc,
      URL,
      Set,
      Array,
      Number,
      String,
      Object,
      Boolean,
      Math,
      Date,
      RegExp,
      setTimeout,
    };
    const fn = vm.runInNewContext(`(${fnStr})`, sandbox);
    return fn(...(args || []));
  };

  return {
    get state() {
      return { tabActiveKey, iframeSrc, storageCleared, isTrailer };
    },
    executeScript({ target, func, args }) {
      const ids = target.frameIds ? target.frameIds : [0, 2, 3];
      const out = [];
      for (const fid of ids) {
        if (fid === 3) {
          out.push({ frameId: 3, result: { found: true, frame_href: trailerIframe.src, frame_visible: false, available_seasons: [1], current_season: 1, current_episode: 1 } });
          continue;
        }
        out.push({ frameId: fid, result: runInContext(func.toString(), fid, args) });
      }
      return Promise.resolve(out);
    },
  };
}

async function runTests() {
  // 1. Multi-tab fanfilm4k layout + arbitrary rotating mirror hostname (NO alloha/stravers/token_movie in URL!)
  const sc = makeDomScenario({ mirrorUrl: "https://mirror-77.example.invalid/watch?id=42&season=3&episode=4" });
  const env = {
    chrome: { scripting: { executeScript: (opts) => sc.executeScript(opts) } },
    getActiveTab: async () => ({ id: 99 }),
    URL,
    setTimeout,
    RegExp,
    Number,
    String,
    Array,
    Object,
    Boolean,
    Math,
    Date,
    Set,
  };
  vm.runInNewContext(src, env);

  // Verify pickBestPlayerState prefers visible frames and ignores trailer frames
  const picked = env.pickBestPlayerState(
    [
      { frameId: 3, result: { found: true, frame_href: "https://x.y/t?a=1", frame_visible: true, available_seasons: [1,2,3], frame_area: 500000 } },
      { frameId: 5, result: { found: true, frame_href: "https://x.y/p", frame_visible: false, available_seasons: [1,2,3,4,5,6,7,8], frame_area: 0 } },
      { frameId: 6, result: { found: true, frame_href: "https://x.y/p2", frame_visible: true, available_seasons: [1,2], frame_area: 360000 } },
    ],
    false
  );
  assert.strictEqual(picked.frameId, 6);

  // Verify hidden iframe refusal inside injectedSelectEpisode
  const hidSandbox = {
    window: { self: { a: 1 }, top: { b: 2 }, innerWidth: 0, innerHeight: 0 },
    document: {},
    setTimeout,
  };
  const hidFn = vm.runInNewContext(`(${env.injectedSelectEpisode.toString()})`, hidSandbox);
  const hidRes = await hidFn(5, 4, 0, "");
  assert.strictEqual(hidRes.found, false);
  assert.strictEqual(hidRes.hidden, true);

  // End-to-end hidden 4kplayer tab activation + dynamic player_host Pass 1 switch to S5E4
  const res = await env.handleSelectPlayerEpisode({ tab_id: 99, season: 5, episode: 4 });
  assert.strictEqual(res.status, "ok", JSON.stringify(res));
  assert.strictEqual(res.method, "iframe_url_params");
  assert.strictEqual(res.tab_activated, true);
  assert.strictEqual(res.verified_season, 5);
  assert.strictEqual(res.verified_episode, 4);
  assert.strictEqual(sc.state.tabActiveKey, "4kplayer");
  assert.strictEqual(sc.state.storageCleared, true);
  assert.ok(sc.state.iframeSrc.includes("season=5") && sc.state.iframeSrc.includes("episode=4"));

  // Fuzzy dubbing matching for spaced STT variants & Russian pronunciations
  assert.strictEqual(env.matchesTranslationFuzzy("lost film", "LostFilm 4K"), true);
  assert.strictEqual(env.matchesTranslationFuzzy("alex film", "AlexFilm 4K"), true);
  assert.strictEqual(env.matchesTranslationFuzzy("жаскьер", "Jaskier 4K"), true);
  assert.strictEqual(env.matchesTranslationFuzzy("дубляж", "Дублированный 4K"), true);
  assert.strictEqual(env.matchesTranslationFuzzy("лост фильм", "Дублированный 4K"), false);

  // Video quality switching (Plyr [data-plyr="quality"]) via injectedControlVideo & handleControlVideo
  const clickedQ = [];
  const lsData = new Map([["plyr", '{"quality":480}'], ["saveTime_88", "123"]]);
  const qLs = {
    get length() { return lsData.size; },
    key(i) { return Array.from(lsData.keys())[i] || null; },
    getItem(k) { return lsData.has(k) ? lsData.get(k) : null; },
    setItem(k, v) { lsData.set(k, String(v)); },
    clear() { lsData.clear(); },
  };
  const plyrButtons = [480, 720, 1080, 2160].map((q) => ({
    textContent: q === 2160 ? "2160p (4K)" : `${q}p`,
    getAttribute(a) { return a === "value" ? String(q) : ""; },
    click() { clickedQ.push(q); },
  }));
  const fakeVideo = {
    paused: false,
    currentSrc: "blob:https://test/v",
    readyState: 4,
    currentTime: 10,
    duration: 1200,
    playbackRate: 1,
    getBoundingClientRect() { return { left: 0, top: 0, width: 800, height: 450 }; },
    scrollIntoView() {},
  };
  const qSandbox = {
    window: { localStorage: qLs, location: { href: "https://player.test/e" } },
    document: {
      fullscreenElement: null,
      querySelectorAll(sel) {
        if (sel === "video") return [fakeVideo];
        if (sel.includes('[data-plyr="quality"]')) return plyrButtons;
        return [];
      },
    },
    Number,
    String,
    Array,
    Map,
    Math,
    JSON,
    RegExp,
    Boolean,
    Promise,
    setTimeout,
  };
  const qFn = vm.runInNewContext(`(${env.injectedControlVideo.toString()})`, qSandbox);
  const qRes1080 = await qFn("quality", 1080);
  assert.strictEqual(qRes1080.quality_set, true);
  assert.strictEqual(qRes1080.quality, 1080);
  assert.strictEqual(clickedQ[clickedQ.length - 1], 1080);
  assert.strictEqual(JSON.parse(lsData.get("plyr")).quality, 1080);

  const qResMax = await qFn("quality", 0);
  assert.strictEqual(qResMax.quality_set, true);
  assert.strictEqual(qResMax.quality, 2160);
  assert.strictEqual(clickedQ[clickedQ.length - 1], 2160);

  // Ensure handleControlVideo routes quality early without touching CDP debugger
  const qEnv = {
    chrome: {
      scripting: {
        executeScript: async () => [{ frameId: 2, result: { found: true, quality_set: true, quality: 2160, available_qualities: [2160, 1080, 720, 480], frame_href: "https://p.t/e", rect: { width: 800, height: 450 } } }],
      },
    },
    getActiveTab: async () => ({ id: 99 }),
    Number,
    String,
    Array,
    Boolean,
  };
  vm.runInNewContext(src, qEnv);
  const hqOut = await qEnv.handleControlVideo({ tab_id: 99, action: "quality", seconds: 0 });
  assert.strictEqual(hqOut.status, "ok");
  assert.strictEqual(hqOut.quality, 2160);

  // Alloha [data-allplay="settings"] -> .allplay__menu "Качество" -> [data-allplay="quality"] (1080p)
  let menuStep = 0;
  const allohaLs = new Map([["allplay", '{"quality":480}']]);
  const aLs = {
    get length() { return allohaLs.size; },
    key(i) { return Array.from(allohaLs.keys())[i] || null; },
    getItem(k) { return allohaLs.has(k) ? allohaLs.get(k) : null; },
    setItem(k, v) { allohaLs.set(k, String(v)); },
    clear() { allohaLs.clear(); },
  };
  const aClicked = [];
  const aGear = { click() { menuStep = 1; } };
  const aQMenu = { textContent: "Качество", click() { menuStep = 2; } };
  const aQBtns = [480, 720, 1080].map((q) => ({
    textContent: `${q}p`,
    getAttribute(a) { return a === "value" ? String(q) : ""; },
    click() { aClicked.push(q); },
  }));
  const aSandbox = {
    window: { localStorage: aLs, location: { href: "https://transfusion-as.stravers.live/?s=4&e=8" } },
    document: {
      fullscreenElement: null,
      querySelectorAll(sel) {
        if (sel === "video") return [fakeVideo];
        if (sel.includes('[data-allplay="quality"]') && menuStep >= 2) return aQBtns;
        if (sel.includes('[data-allplay="settings"]') && !sel.includes("~") && !sel.includes("aria-expanded")) return [aGear];
        if (sel.includes(".allplay__menu") && menuStep >= 1) return [aQMenu];
        return [];
      },
    },
    Number, String, Array, Map, Math, JSON, RegExp, Boolean, Promise, setTimeout,
  };
  const aQFn = vm.runInNewContext(`(${env.injectedControlVideo.toString()})`, aSandbox);
  const aRes = await aQFn("quality", 1080);
  assert.strictEqual(aRes.quality_set, true);
  assert.strictEqual(aRes.quality, 1080);
  assert.deepStrictEqual(aClicked, [1080]);
  assert.strictEqual(JSON.parse(allohaLs.get("allplay")).quality, 1080);

  // Unmute clears v.muted, restores volume, and avoids double-toggling muteBtn when already unmuted;
  // only clicks muteBtn + requests CDP physical click if programmatic unmute stays blocked.
  let muteBtnClicked = false;
  const mutedVideo = {
    paused: false,
    muted: true,
    volume: 0,
    currentSrc: "blob:https://test/v",
    readyState: 4,
    currentTime: 5,
    duration: 1000,
    playbackRate: 1,
    getBoundingClientRect() { return { left: 0, top: 0, width: 800, height: 450 }; },
    scrollIntoView() {},
  };
  const muteBtn = {
    getAttribute(a) { return a === "aria-pressed" ? "true" : ""; },
    classList: { contains: (c) => c === "allplay__control--pressed" },
    getBoundingClientRect() { return { left: 10, top: 410, width: 32, height: 32 }; },
    click() { muteBtnClicked = true; },
  };
  const unmuteSandbox = {
    window: { localStorage: aLs, location: { href: "https://player.test/u" } },
    document: {
      fullscreenElement: null,
      querySelectorAll(sel) {
        if (sel === "video") return [mutedVideo];
        if (sel.includes('[data-allplay="mute"]')) return [muteBtn];
        return [];
      },
    },
    Number, String, Array, Map, Math, JSON, RegExp, Boolean, Promise, setTimeout,
  };
  const uFn = vm.runInNewContext(`(${env.injectedControlVideo.toString()})`, unmuteSandbox);
  const uRes = await uFn("unmute", null);
  assert.strictEqual(uRes.muted, false);
  assert.strictEqual(uRes.volume, 1);
  assert.strictEqual(muteBtnClicked, false);

  const lockedVideo = {
    paused: false,
    get muted() { return true; },
    set muted(_v) {},
    volume: 0,
    currentSrc: "blob:https://test/v",
    readyState: 4,
    currentTime: 5,
    duration: 1000,
    playbackRate: 1,
    getBoundingClientRect() { return { left: 0, top: 0, width: 800, height: 450 }; },
    scrollIntoView() {},
  };
  const lockedSandbox = {
    window: { localStorage: aLs, location: { href: "https://player.test/u2" } },
    document: {
      fullscreenElement: null,
      querySelectorAll(sel) {
        if (sel === "video") return [lockedVideo];
        if (sel.includes('[data-allplay="mute"]')) return [muteBtn];
        return [];
      },
    },
    Number, String, Array, Map, Math, JSON, RegExp, Boolean, Promise, setTimeout,
  };
  const uFn2 = vm.runInNewContext(`(${env.injectedControlVideo.toString()})`, lockedSandbox);
  const uRes2 = await uFn2("unmute", null);
  assert.strictEqual(muteBtnClicked, true);
  assert.strictEqual(uRes2.needs_physical_click, true);
  assert.strictEqual(uRes2.btn_rect.width, 32);

  // Relative episode switch preserves BOTH current season AND current Alloha dubbing ID
  let relIframeSrc = "https://mirror-77.example.invalid/watch?id=42";
  const relIframe = {
    get src() { return relIframeSrc; },
    set src(v) { relIframeSrc = v; },
    getAttribute(k) { return k === "src" ? relIframeSrc : ""; },
    getBoundingClientRect() { return { width: 800, height: 450 }; },
    closest(sel) { return sel.includes("player") ? {} : null; },
  };
  const relEnv = {
    chrome: {
      scripting: {
        executeScript: async ({ target, func, args }) => {
          const fnS = func.toString();
          if (target.allFrames && fnS.includes("available_translation_map")) {
            const sp = new URL(relIframeSrc).searchParams;
            return [{
              frameId: 2,
              result: {
                found: true,
                engine: "alloha",
                player_host: "mirror-77.example.invalid",
                frame_href: relIframeSrc,
                frame_visible: true,
                frame_area: 360000,
                current_season: Number(sp.get("season") || 4),
                current_episode: Number(sp.get("episode") || 8),
                available_seasons: [1, 2, 3, 4, 5],
                available_episodes: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10],
                current_translation: "LostFilm 4K",
                available_translations: ["Дублированный 4K", "LostFilm 4K"],
                available_translation_map: { "Дублированный 4K": "66", "LostFilm 4K": "34" },
              },
            }];
          }
          if (target.allFrames) return [{ frameId: 2, result: true }];
          const topSandbox = {
            document: { querySelectorAll: (s) => (s === "iframe" ? [relIframe] : []) },
            window: { getComputedStyle: () => ({ display: "block", visibility: "visible" }) },
            URL, Number, String, Array, Boolean, Date, RegExp,
          };
          const fn = vm.runInNewContext(`(${fnS})`, topSandbox);
          return [{ frameId: 0, result: fn(...(args || [])) }];
        },
      },
    },
    getActiveTab: async () => ({ id: 99 }),
    URL, setTimeout, RegExp, Number, String, Array, Object, Boolean, Math, Date, Set,
  };
  vm.runInNewContext(src, relEnv);
  const relRes = await relEnv.handleSelectPlayerEpisode({ tab_id: 99, relative: 1 });
  assert.strictEqual(relRes.status, "ok", JSON.stringify(relRes));
  assert.strictEqual(relRes.verified_season, 4);
  assert.strictEqual(relRes.verified_episode, 9);
  assert.ok(relIframeSrc.includes("season=4") && relIframeSrc.includes("episode=9") && relIframeSrc.includes("translation=34"), relIframeSrc);
  console.log("PLAYER_AGENT_BEHAVIOR_OK");
}

runTests().catch((err) => { console.error(err); process.exit(1); });
'''
        proc = subprocess.run(
            ["node", "-e", node_script, str(js_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
        self.assertIn("PLAYER_AGENT_BEHAVIOR_OK", proc.stdout)

        # Python video quality command parsing + fast voice routing (including unified multi-modifier combos)
        from friday.tools.browser_bridge import _parse_video_command
        from friday.core.fast_routes.media_ayugram import try_series_video_fast_route
        from friday.tools import site_recipes as sr

        self.assertEqual(_parse_video_command("quality 4k"), ("quality", 2160.0))
        self.assertEqual(_parse_video_command("quality 1080p"), ("quality", 1080.0))
        self.assertEqual(_parse_video_command("quality max"), ("quality", 0.0))

        calls: list[tuple[str, float | None]] = []
        dub_calls: list[tuple[str, bool]] = []
        combo_sw_calls: list[dict[str, object]] = []
        combo_rec_calls: list[dict[str, object]] = []

        class _StubFr:
            @staticmethod
            def is_plugin_enabled(name: str) -> bool:
                return True

            @staticmethod
            def is_bridge_connected() -> bool:
                return True

            @staticmethod
            def _pick_saved_media_site_url() -> str:
                return "https://v17.fanfilm4k.media/"

            @staticmethod
            def _ordinals_to_digits(txt: str) -> str:
                return txt

            @staticmethod
            def _emit(*_a, **_kw) -> None:
                return None

            @staticmethod
            def browser_video(action: str, seconds: float | None = None) -> dict[str, object]:
                calls.append((action, seconds))
                return {"status": "ok", "quality": 2160 if not seconds or seconds == 2160 else int(seconds)}

            @staticmethod
            def switch_active_tab_episode(**kw: object) -> dict[str, object]:
                combo_sw_calls.append(dict(kw))
                dub_calls.append((str(kw.get("translation") or ""), bool(kw.get("fullscreen"))))
                q_val = kw.get("quality")
                return {
                    "status": "ok",
                    "verified_translation": "LostFilm 4K",
                    "quality": 2160 if q_val == 0.0 else int(q_val or 0),
                }

            @staticmethod
            def run_site_media_recipe(**kw: object) -> dict[str, object]:
                combo_rec_calls.append(dict(kw))
                q_val = kw.get("quality")
                return {
                    "status": "ok",
                    "translation": "LostFilm 4K",
                    "quality": 2160 if q_val == 0.0 else int(q_val or 0),
                    "video": {"fullscreen": True},
                }

        out_1080 = try_series_video_fast_route(_StubFr(), "поставь качество 1080", None)
        out_1080_pi = try_series_video_fast_route(_StubFr(), "включи качество 1080 пи", None)
        out_4k = try_series_video_fast_route(_StubFr(), "переключи качество на 4к", None)
        out_max = try_series_video_fast_route(_StubFr(), "поставь максимальное качество", None)
        out_max_inf = try_series_video_fast_route(_StubFr(), "включить максимальное качество", None)
        out_compound = try_series_video_fast_route(_StubFr(), "включи качество 1080 p и разверни на весь экран", None)
        out_dub_inv = try_series_video_fast_route(_StubFr(), "включи lost film озвучку", None)
        out_dub_fs = try_series_video_fast_route(_StubFr(), "включи озвучку lost film и разверни на весь экран", None)
        self.assertEqual(out_1080, "Поставила качество 1080p.")
        self.assertEqual(out_1080_pi, "Поставила качество 1080p.")
        self.assertEqual(out_4k, "Поставила качество 4K (2160p).")
        self.assertEqual(out_max, "Поставила качество 4K (2160p).")
        self.assertEqual(out_max_inf, "Поставила качество 4K (2160p).")
        self.assertEqual(out_compound, "Поставила качество 1080p и развернула на весь экран.")
        self.assertEqual(out_dub_inv, "Переключила озвучку: LostFilm 4K.")
        self.assertEqual(out_dub_fs, "Переключила озвучку: LostFilm 4K и развернула на весь экран.")
        self.assertEqual(
            calls,
            [("quality", 1080.0), ("quality", 1080.0), ("quality", 2160.0), ("quality", 0.0), ("quality", 0.0), ("quality", 1080.0), ("fullscreen", None)],
        )
        self.assertEqual(dub_calls, [("lost film", False), ("lost film", True)])

        # Unified multi-modifier combo commands
        combo_sw_calls.clear()
        combo_rec_calls.clear()
        c1 = try_series_video_fast_route(_StubFr(), "поменяй озвучку на lost film и качество 1080", None)
        c2 = try_series_video_fast_route(_StubFr(), "включи 5 сезон 4 серию в озвучке lost film в максимальном качестве и разверни на весь экран", None)
        c3 = try_series_video_fast_route(_StubFr(), "следующую серию в максимальном качестве на весь экран", None)
        c4 = try_series_video_fast_route(_StubFr(), "включи игру престолов 5 сезон 4 серию в озвучке lost film качество 1080 на весь экран", None)
        self.assertIn("1080p", c1 or "")
        self.assertIn("5 сезон 4 серию", c2 or "")
        self.assertIn("4K (2160p)", c2 or "")
        self.assertIn("на весь экран", c2 or "")
        self.assertIn("следующую серию", c3 or "")
        self.assertIn("4K (2160p)", c3 or "")
        self.assertIn("1080p", c4 or "")
        self.assertEqual(combo_sw_calls[0], {"episode": 0, "season": 0, "from_start": False, "fullscreen": False, "translation": "lost film", "quality": 1080.0})
        self.assertEqual(combo_sw_calls[1], {"episode": 4, "season": 5, "from_start": False, "fullscreen": True, "translation": "lost film", "quality": 0.0})
        self.assertEqual(combo_sw_calls[2], {"episode": 0, "season": 0, "from_start": False, "fullscreen": True, "relative": 1, "quality": 0.0})
        self.assertEqual(combo_rec_calls[0]["query"], "игру престолов")
        self.assertEqual(combo_rec_calls[0]["season"], 5)
        self.assertEqual(combo_rec_calls[0]["episode"], 4)
        self.assertEqual(combo_rec_calls[0]["translation"], "lost film")
        self.assertEqual(combo_rec_calls[0]["quality"], 1080.0)
        self.assertTrue(combo_rec_calls[0]["fullscreen"])

        # _ensure_autoplay_started auto-unmutes silently muted players
        bv_calls: list[str] = []

        def _fake_bv(act: str, tab_id: int = 0) -> dict[str, object]:
            bv_calls.append(act)
            if act == "status":
                return {"status": "ok", "found": True, "paused": False, "has_src": True, "muted": True, "volume": 0.0}
            return {"status": "ok", "muted": False, "volume": 1.0}

        with patch.object(sr, "browser_video", side_effect=_fake_bv):
            auto_res = sr._ensure_autoplay_started(99)
        self.assertEqual(bv_calls, ["status", "unmute"])
        self.assertFalse(auto_res["muted"])
        self.assertEqual(auto_res["volume"], 1.0)

        # Direct prompt keeps static profile prefix BEFORE dynamic timestamp for local KV-cache reuse
        from types import SimpleNamespace
        from friday.core import agent as ag_mod
        from friday.core.agent_llm import build_direct_system_prompt

        fake_ag = SimpleNamespace(_current_user_text="привет", _discussion_mode=False, _rolling_summary="")
        with (
            patch.object(ag_mod, "get_ui_language", return_value="ru"),
            patch.object(ag_mod, "load_profile_md", return_value="# Профиль\nЛюбит фильмы"),
            patch.object(ag_mod, "format_memories_for_prompt", return_value=""),
        ):
            direct_p = build_direct_system_prompt(fake_ag)
        self.assertIn("Профиль пользователя:", direct_p)
        self.assertIn("Текущие дата и время пользователя:", direct_p)
        self.assertLess(direct_p.index("Профиль пользователя:"), direct_p.index("Текущие дата и время пользователя:"))

        # Rich Game of Thrones season+episode+fullscreen quote phrasing matches fast route cleanly (no LLM)
        combo_rec_calls.clear()
        fs_fb_calls: list[dict[str, object]] = []

        class _StubGotFr:
            def is_plugin_enabled(self, _pid: str) -> bool:
                return True

            def is_bridge_connected(self) -> bool:
                return True

            def _ordinals_to_digits(self, s: str) -> str:
                return fr._ordinals_to_digits(s)

            def _pick_saved_media_site_url(self) -> str:
                return "https://example-media.invalid/"

            def run_site_media_recipe(self, **kw: object) -> dict[str, object]:
                combo_rec_calls.append(dict(kw))
                return {"status": "fallback_needed", "step": "fullscreen", "tab_id": 77}

            def browser_video(self, act: str, tab_id: int = 0) -> dict[str, object]:
                fs_fb_calls.append({"action": act, "tab_id": tab_id})
                return {"status": "ok", "fullscreen": True}

            def _emit(self, *_a: object) -> None:
                return

        got_reply = try_series_video_fast_route(
            _StubGotFr(),
            'включи мне "игру престолов", третий сезон, четвёртую серию "и разверни на весь экран"',
            None,
        )
        self.assertEqual(got_reply, "Включила и развернула на весь экран.")
        self.assertEqual(len(combo_rec_calls), 1)
        self.assertEqual(combo_rec_calls[0]["season"], 3)
        self.assertEqual(combo_rec_calls[0]["episode"], 4)
        self.assertTrue(combo_rec_calls[0]["fullscreen"])
        self.assertEqual(fs_fb_calls, [{"action": "fullscreen", "tab_id": 77}])

    def test_fast_weather_route_and_metno_fallback_parsing(self) -> None:
        from types import SimpleNamespace
        from friday.core import fast_router as fr
        from friday.tools import briefing

        briefing._GEO_CACHE.clear()

        class _FakeWeatherClient:
            def __init__(self, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url, params=None, **_kwargs):
                if "geocoding-api.open-meteo.com" in url:
                    return SimpleNamespace(
                        status_code=200,
                        json=lambda: {
                            "results": [
                                {"name": "Тюмень", "latitude": 57.1522, "longitude": 65.5272}
                            ]
                        },
                    )
                if "api.met.no" in url:
                    return SimpleNamespace(
                        status_code=200,
                        json=lambda: {
                            "properties": {
                                "timeseries": [
                                    {
                                        "data": {
                                            "instant": {
                                                "details": {
                                                    "air_temperature": -6.6,
                                                    "wind_speed": 4.1,
                                                }
                                            },
                                            "next_1_hours": {
                                                "summary": {"symbol_code": "cloudy"}
                                            },
                                        }
                                    }
                                ]
                            }
                        },
                    )
                return SimpleNamespace(status_code=404, json=lambda: {})

        with (
            patch.object(briefing.httpx2, "Client", _FakeWeatherClient),
            patch.object(briefing, "get_weather_city", return_value=""),
            patch.object(briefing, "load_profile_md", return_value="# О пользователе\n- Город: Тюмень"),
        ):
            r_def = fr.try_fast_route("Какая сейчас погода?")
            r_city = fr.try_fast_route("Погода в Тюмени")
            self.assertEqual(r_def, "В городе Тюмень сейчас -7°C, пасмурно, ветер 4 м/с.")
            self.assertEqual(r_city, "В городе Тюмень сейчас -7°C, пасмурно, ветер 4 м/с.")

        # Multi-day forecast is not swallowed by current-weather fast route
        with patch.object(briefing, "resolve_default_weather_city", return_value="Тюмень"):
            self.assertIsNone(fr.try_fast_route("Какая погода завтра?"))


if __name__ == "__main__":
    unittest.main()
