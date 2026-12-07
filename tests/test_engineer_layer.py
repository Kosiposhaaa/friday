"""Unit tests for Background Engineer layer (detection, sandbox safety, ConfirmGate, Subagent call delivery & UI)."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from friday.core import confirm_gate as cg
from friday.core import engineer as eng
from friday.core import tools_facade as tf
from friday.core.plugin_manager import reset_plugin_manager_for_tests, set_plugin_enabled
from friday.core.subagents import SubagentManager
from friday.runtime.event_handlers import build_event_handlers
from friday.ui.panel_routes import dispatch_get, dispatch_post


class EngineerLayerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        reset_plugin_manager_for_tests(Path(self._tmp.name) / "plugins_state.json")

    def tearDown(self) -> None:
        cg.set_confirm_ui_callbacks(None, None)
        reset_plugin_manager_for_tests(None)
        self._tmp.cleanup()

    def test_config_persistence_and_backend_resolution(self) -> None:
        from friday.config import llm as llm_cfg

        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / ".env"
            env_file.write_text("", encoding="utf-8")
            with (
                patch.dict(os.environ, {}, clear=False),
                patch("friday.config.base.ENV_PATH", env_file),
                patch("friday.config.base._upsert_env_var", side_effect=lambda k, v: os.environ.__setitem__(k, v)),
                patch("friday.config.llm._upsert_env", side_effect=lambda k, v: os.environ.__setitem__(k, v)),
                patch("friday.config.llm._load_cfg", return_value=None),
            ):
                for k in (
                    "FRIDAY_ENGINEER_BACKEND",
                    "FRIDAY_ENGINEER_WORKDIR",
                    "FRIDAY_ENGINEER_TIMEOUT_SEC",
                    "FRIDAY_ENGINEER_CONFIRM",
                ):
                    os.environ.pop(k, None)

                self.assertEqual(llm_cfg.get_engineer_backend(), "auto")
                self.assertEqual(llm_cfg.get_engineer_timeout_sec(), 300)
                self.assertTrue(llm_cfg.is_engineer_confirm_required())

                self.assertEqual(llm_cfg.save_engineer_backend("claude_code"), "claude_code")
                self.assertEqual(llm_cfg.save_engineer_backend("invalid_xyz"), "auto")
                self.assertEqual(llm_cfg.save_engineer_timeout_sec(99999), 1800)
                self.assertEqual(llm_cfg.save_engineer_timeout_sec(5), 30)
                self.assertFalse(llm_cfg.save_engineer_confirm_required(False))
                self.assertFalse(llm_cfg.is_engineer_confirm_required())

        with patch.object(eng.shutil, "which", side_effect=lambda name: rf"C:\bin\{name}.cmd" if name in {"claude", "codex"} else None):
            det = eng.detect_engineer_backends()
            self.assertTrue(det["builtin"]["available"])
            self.assertTrue(det["claude_code"]["available"])
            self.assertTrue(det["codex"]["available"])
            self.assertFalse(det["gemini_cli"]["available"])
            self.assertEqual(eng.resolve_effective_backend("auto", detected=det)[0], "claude_code")
            self.assertEqual(eng.resolve_effective_backend("gemini_cli", detected=det)[0], "unavailable")
            self.assertEqual(eng.resolve_effective_backend("off", detected=det)[0], "off")

    def test_sandbox_workdir_safety_and_auto_checkpoint(self) -> None:
        with self.assertRaises(ValueError):
            eng.resolve_engineer_workdir(r"C:\Windows", create=False)
        with self.assertRaises(ValueError):
            eng.resolve_engineer_workdir(r"C:", create=False)

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "demo_repo"
            repo.mkdir()
            (repo / ".git").mkdir()

            fake_proc = MagicMock()
            fake_proc.returncode = 0
            fake_proc.poll.return_value = 0
            fake_proc.communicate.return_value = (b"CLI_DONE_OK", b"")

            with (
                patch.object(eng, "create_checkpoint", return_value={"status": "ok"}) as m_cp,
                patch.object(eng.subprocess, "Popen", return_value=fake_proc) as m_popen,
            ):
                worker = eng.EngineerWorker(
                    backend="claude_code",
                    exe_path=r"C:\bin\claude.CMD",
                    workdir=repo,
                    timeout_sec=30,
                    auto_checkpoint=True,
                )
                out = worker.ask("Создай тест")

            self.assertEqual(out, "CLI_DONE_OK")
            m_cp.assert_called_once_with(project=str(repo), label="before-engineer")
            popen_kw = m_popen.call_args.kwargs
            self.assertEqual(popen_kw["cwd"], str(repo))
            self.assertEqual(popen_kw["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.assertEqual(popen_kw["stdin"], subprocess.PIPE)

    def test_worker_cancellation_terminates_process(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            started = threading.Event()
            release = threading.Event()
            fake_proc = MagicMock()
            fake_proc.poll.return_value = None

            def _blocking_comm(input=None):
                started.set()
                release.wait(timeout=3.0)
                return (b"", b"terminated")

            fake_proc.communicate.side_effect = _blocking_comm
            fake_proc.terminate.side_effect = lambda: release.set()

            with patch.object(eng.subprocess, "Popen", return_value=fake_proc):
                worker = eng.EngineerWorker(
                    backend="claude_code",
                    exe_path=r"C:\bin\claude.CMD",
                    workdir=work,
                    timeout_sec=60,
                    auto_checkpoint=False,
                )
                res_box: list[str] = []
                th = threading.Thread(target=lambda: res_box.append(worker.ask("long task")), daemon=True)
                th.start()
                self.assertTrue(started.wait(timeout=2.0))
                worker.cancel()
                th.join(timeout=3.0)

            self.assertTrue(worker.is_cancelled)
            self.assertEqual(res_box, [""])
            fake_proc.terminate.assert_called_once()

    def test_confirm_gate_facade_gating_and_call_delivery(self) -> None:
        cg.set_confirm_ui_callbacks(None, None)
        with (
            patch.object(eng, "is_engineer_confirm_required", return_value=True),
            patch.object(eng, "get_engineer_backend", return_value="builtin"),
        ):
            gated = tf.system("engineer_run", command="Скрипт", content="Сделай тестовый скрипт")
        self.assertEqual(gated["status"], "needs_confirmation")
        self.assertFalse(gated.get("approved"))

        set_plugin_enabled("cron_subagents", False)
        self.assertEqual(tf.system("engineer_status")["status"], "disabled")
        set_plugin_enabled("cron_subagents", True)

        # Subagent call delivery hook triggers tg_call_owner when 'call' in deliver
        panel_stub = MagicMock()
        overlay_stub = MagicMock()
        speaker_stub = MagicMock()
        speaker_stub.enabled = False
        ctx = SimpleNamespace(panel=panel_stub, overlay=overlay_stub, speaker=speaker_stub)
        cbs = build_event_handlers(ctx)

        mgr = SubagentManager()
        done_evt = threading.Event()

        def _deliver(snap):
            cbs["on_subagent_deliver"](snap)
            done_evt.set()

        mgr.configure(on_deliver=_deliver)
        dummy_worker = SimpleNamespace(ask=lambda goal, max_steps=None: "Готово, скрипт работает.", is_cancelled=False)
        with (
            patch("friday.runtime.event_handlers.send_text_to_phone") as m_tg,
            patch("friday.tools.tg_call.tg_call_owner") as m_call,
        ):
            sp = mgr.spawn("Тест", title="Скрипт OBS", deliver="island,telegram,call", worker_override=dummy_worker)
            self.assertIn(sp["status"], {"running", "queued"})
            self.assertTrue(done_evt.wait(timeout=3.0))
            m_tg.assert_called_once()
            m_call.assert_called_once()
            self.assertIn("Скрипт OBS", m_call.call_args.kwargs["opening_text"])

    def test_panel_routes_and_static_ui_wiring(self) -> None:
        st_res = dispatch_get(None, "/api/engineer/status", {})
        self.assertTrue(st_res and st_res["ok"])
        self.assertIn("backends", st_res)
        self.assertIn("builtin", st_res["backends"])
        self.assertIn("model_presets", st_res)
        self.assertIn("claude_code", st_res["model_presets"])

        with patch("friday.ui.panel_routes.chat_workspace.test_engineer_backend", return_value={"ok": True, "backend": "builtin"}):
            t_res = dispatch_post(None, "/api/engineer/test", {"backend": "auto"})
        self.assertEqual(t_res, {"ok": True, "backend": "builtin"})

        root = Path(__file__).resolve().parent.parent / "friday" / "ui" / "static"
        html = (root / "panel.html").read_text(encoding="utf-8")
        app_js = (root / "js" / "app.js").read_text(encoding="utf-8")
        for eid in (
            'id="cardEngineer"',
            'id="engineer_backend"',
            'id="engineer_model_preset"',
            'id="engineer_model_custom"',
            'id="engineer_effort"',
            'id="engineer_net_mode"',
            'id="engineer_proxy"',
            'onclick="testEngineerBackend()"',
            'onclick="saveEngineerSettings()"',
            'onchange="onEngineerBackendChange()"',
            'onchange="onEngineerModelPresetChange()"',
            'onchange="onEngineerNetModeChange()"',
        ):
            self.assertIn(eid, html)
        for js_fn in (
            "testEngineerBackend",
            "saveEngineerSettings",
            "onEngineerBackendChange",
            "onEngineerModelPresetChange",
            "onEngineerNetModeChange",
        ):
            self.assertIn(js_fn, app_js)

    def test_cli_env_strips_friday_proxy_vars(self) -> None:
        with patch.dict(
            os.environ,
            {
                "HTTP_PROXY": "socks5h://127.0.0.1:1081",
                "HTTPS_PROXY": "socks5h://127.0.0.1:1081",
                "ALL_PROXY": "socks5h://127.0.0.1:1081",
                "KEEP_ME": "yes",
            },
            clear=False,
        ):
            cleaned = eng._clean_cli_env()
        self.assertNotIn("HTTP_PROXY", cleaned)
        self.assertNotIn("HTTPS_PROXY", cleaned)
        self.assertNotIn("ALL_PROXY", cleaned)
        self.assertEqual(cleaned.get("KEEP_ME"), "yes")

        fake_proc = MagicMock()
        fake_proc.returncode = 0
        fake_proc.poll.return_value = 0
        fake_proc.communicate.return_value = (b"OK", b"")
        with (
            patch.dict(os.environ, {"HTTPS_PROXY": "http://127.0.0.1:1081"}, clear=False),
            patch.object(eng.subprocess, "Popen", return_value=fake_proc) as m_popen,
        ):
            eng._run_subprocess_cli(["claude.exe"], cwd=Path("."), stdin_text="hi", timeout_sec=10, cancel_event=threading.Event())
        self.assertNotIn("HTTPS_PROXY", m_popen.call_args.kwargs["env"])

    def test_windows_cmd_shim_unwraps_to_native_exe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bin_dir = root / "node_modules" / "@anthropic-ai" / "claude-code" / "bin"
            bin_dir.mkdir(parents=True)
            real_exe = bin_dir / "claude.exe"
            real_exe.write_bytes(b"MZ")

            shim = root / "claude.CMD"
            shim.write_text(
                '@ECHO off\r\n"%dp0%\\node_modules\\@anthropic-ai\\claude-code\\bin\\claude.exe"   %*\r\n',
                encoding="utf-8",
            )
            with patch.object(eng.sys, "platform", "win32"):
                resolved = eng._resolve_windows_native_exe(str(shim))
            self.assertEqual(Path(resolved), real_exe.resolve())

    def test_smoke_test_claude_cmd_passes_empty_tools(self) -> None:
        cmd, inp = eng._build_cli_command("claude_code", "claude.exe", "hi", smoke_test=True)
        self.assertEqual(inp, "hi")
        self.assertIn("--tools", cmd)
        self.assertNotIn("--include-partial-messages", cmd)
        idx = cmd.index("--tools")
        self.assertEqual(cmd[idx + 1], "")

        work_cmd, _ = eng._build_cli_command("claude_code", "claude.exe", "build", smoke_test=False)
        self.assertIn("stream-json", work_cmd)
        self.assertIn("--verbose", work_cmd)
        self.assertIn("--include-partial-messages", work_cmd)

    def test_claude_stream_json_progress_and_chat_first_delivery(self) -> None:
        import io
        import json
        from friday.core.event_bus import TOPIC_ENGINEER_PROGRESS, emit
        from friday.runtime.event_handlers import subscribe_runtime_bus_handlers

        p1, t1, _ = eng._extract_claude_stream_progress({"type": "system", "subtype": "init"})
        self.assertEqual(p1, "Запускает сессию…")
        self.assertIsNone(t1)

        p2, _, _ = eng._extract_claude_stream_progress(
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Write", "input": {"file_path": "/tmp/index.html"}}]}}
        )
        self.assertEqual(p2, "Пишет index.html…")

        _, t3, _ = eng._extract_claude_stream_progress({"type": "result", "result": "Лендинг создан."})
        self.assertEqual(t3, "Лендинг создан.")

        # Test partial stream_event tracking (thinking_delta + input_json_delta with file_path + text_delta)
        tracker = eng._ClaudeStreamTracker()
        pr_s, _, _ = tracker.process(
            {"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "thinking"}}},
            now=10.0,
        )
        self.assertEqual(pr_s, "Думает…")
        pr_td, _, _ = tracker.process(
            {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "x" * 1024}}},
            now=13.0,
        )
        self.assertEqual(pr_td, "Думает… (1.0 КБ)")

        pr_ws, _, _ = tracker.process(
            {"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "tool_use", "name": "Write"}}},
            now=14.0,
        )
        self.assertEqual(pr_ws, "Пишет файл…")
        pr_wd, _, _ = tracker.process(
            {
                "type": "stream_event",
                "event": {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": '{"file_path": "C:/p/landing.html", "content": "'}},
            },
            now=14.2,
        )
        self.assertEqual(pr_wd, "Пишет landing.html…")
        pr_wd2, _, _ = tracker.process(
            {
                "type": "stream_event",
                "event": {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": "a" * 1024}},
            },
            now=17.0,
        )
        self.assertTrue(pr_wd2 and pr_wd2.startswith("Пишет landing.html… ("))

        stream_lines = (
            json.dumps({"type": "system", "subtype": "init"}) + "\n"
            + json.dumps({"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "thinking"}}}) + "\n"
            + json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Write", "input": {"file_path": "a/index.html"}}]}}) + "\n"
            + json.dumps({"type": "result", "result": "STREAM_FINAL_OK"}) + "\n"
        ).encode("utf-8")

        class _PipeProc:
            returncode = 0

            def __init__(self) -> None:
                self.stdin = io.BytesIO()
                self.stdout = io.BytesIO(stream_lines)
                self.stderr = io.BytesIO(b"")

            def poll(self) -> int:
                return 0

            def wait(self) -> int:
                return 0

        seen_prog: list[str] = []
        with patch.object(eng.subprocess, "Popen", return_value=_PipeProc()):
            rc, out, _err, to = eng._run_subprocess_cli(
                ["claude.exe"],
                cwd=Path("."),
                stdin_text="build",
                timeout_sec=30,
                cancel_event=threading.Event(),
                stream_json=True,
                on_progress=seen_prog.append,
            )
        self.assertEqual(rc, 0)
        self.assertFalse(to)
        self.assertEqual(out, "STREAM_FINAL_OK")
        self.assertIn("Думает…", seen_prog)
        self.assertIn("Пишет index.html…", seen_prog)

        panel_stub = MagicMock()
        overlay_stub = MagicMock()
        speaker_stub = MagicMock()
        speaker_stub.enabled = False
        ctx = SimpleNamespace(panel=panel_stub, overlay=overlay_stub, speaker=speaker_stub)
        unsubs = subscribe_runtime_bus_handlers(ctx)
        cbs = build_event_handlers(ctx)
        try:
            emit(
                TOPIC_ENGINEER_PROGRESS,
                {"run_id": "r123", "title": "Лендинг", "backend": "claude_code", "message": "Пишет index.html…", "status": "running", "elapsed_s": 7},
                source="engineer",
            )
            panel_stub.push_event.assert_called_with(
                "engineer_progress",
                "[Лендинг] Пишет index.html…",
                source="engineer_progress",
                meta={
                    "run_id": "r123",
                    "title": "Лендинг",
                    "backend": "claude_code",
                    "workdir": "",
                    "step": "Пишет index.html…",
                    "status": "running",
                    "elapsed_s": 7,
                    "heartbeat": False,
                },
            )
            overlay_stub.show_toast.assert_not_called()

            panel_stub.reset_mock()
            with patch("friday.runtime.event_handlers.send_text_to_phone") as m_tg:
                cbs["on_subagent_deliver"]({"id": "bg_1", "title": "Тест", "deliver": ["chat"], "result": "Готово."})
                panel_stub.push_event.assert_called_once()
                overlay_stub.show_toast.assert_not_called()
                m_tg.assert_not_called()

            # Ensure SubagentManager does NOT rewrite deliver="chat" back to ["island", "telegram"]
            panel_stub.reset_mock()
            mgr_chat = SubagentManager()
            done_chat = threading.Event()
            seen_snaps: list[dict[str, object]] = []

            def _deliver_chat(snap):
                seen_snaps.append(snap)
                cbs["on_subagent_deliver"](snap)
                done_chat.set()

            mgr_chat.configure(on_deliver=_deliver_chat)
            dummy_chat_w = SimpleNamespace(ask=lambda goal, max_steps=None: "Лендинг готов.", is_cancelled=False)
            with patch("friday.runtime.event_handlers.send_text_to_phone") as m_tg2:
                mgr_chat.spawn("Сделай лендинг", title="Лендинг", deliver="chat", worker_override=dummy_chat_w)
                self.assertTrue(done_chat.wait(timeout=3.0))
                self.assertEqual(seen_snaps[0]["deliver"], ["chat"])
                panel_stub.push_event.assert_called_once()
                overlay_stub.show_toast.assert_not_called()
                m_tg2.assert_not_called()
        finally:
            for u in unsubs:
                u()

        prompts_txt = (Path(__file__).resolve().parent.parent / "friday" / "core" / "agent_prompts.py").read_text(encoding="utf-8")
        self.assertNotIn('app_name="island,telegram,call"', prompts_txt)

    def test_voice_confirm_resolves_while_busy_and_task_active(self) -> None:
        from friday.voice.listener_live_stt import on_dg_live_result

        cg.set_confirm_ui_callbacks(lambda _r: None, None)
        gate_res: dict[str, object] = {}

        def _ask_gate() -> None:
            gate_res.update(cg.request_confirmation("engineer_run", "Запустить?", timeout_sec=5.0))

        th = threading.Thread(target=_ask_gate, daemon=True)
        try:
            th.start()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and cg.get_pending_confirmation() is None:
                time.sleep(0.02)
            self.assertIsNotNone(cg.get_pending_confirmation())

            stub_listener = SimpleNamespace(
                _recording=False,
                _training_paused=False,
                _busy=True,
                _dg_lock=threading.Lock(),
                _dg_live_armed=True,
                _dg_pending_parts=["создай сайт"],
                _dg_live_latest_cmd="",
                _wake_words={"пятница"},
                speaker=SimpleNamespace(is_speaking=False, seconds_since_speech=5.0, recent_spoken_text="Запустить? Скажите да"),
                _is_any_task_active=lambda: True,
                _trigger_cancel=MagicMock(),
            )
            with patch("friday.voice.listener.get_audio_mode", return_value="headphones"):
                on_dg_live_result(stub_listener, "да", True, True)
            th.join(timeout=2.0)
            self.assertTrue(gate_res.get("approved"))
            stub_listener._trigger_cancel.assert_not_called()
        finally:
            cg.set_confirm_ui_callbacks(None, None)

    def test_components_css_styles_tel_and_email_inputs(self) -> None:
        css_path = Path(__file__).resolve().parent.parent / "friday" / "ui" / "static" / "css" / "components.css"
        css_txt = css_path.read_text(encoding="utf-8")
        for inp_sel in ("input[type='tel']", "input[type='email']", "input[type='url']", "input[type='search']"):
            self.assertIn(inp_sel, css_txt)

    def test_model_presets_cli_flags_and_three_network_modes(self) -> None:
        import json
        from friday.config import llm as llm_cfg

        # 1. Persist model, effort, net_mode, custom proxy
        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / ".env"
            env_file.write_text("", encoding="utf-8")
            with (
                patch.dict(os.environ, {}, clear=False),
                patch("friday.config.base.ENV_PATH", env_file),
                patch("friday.config.base._upsert_env_var", side_effect=lambda k, v: os.environ.__setitem__(k, v)),
                patch("friday.config.llm._upsert_env", side_effect=lambda k, v: os.environ.__setitem__(k, v)),
                patch("friday.config.llm._load_cfg", return_value=None),
            ):
                for k in ("FRIDAY_ENGINEER_MODEL", "FRIDAY_ENGINEER_EFFORT", "FRIDAY_ENGINEER_NET_MODE", "FRIDAY_ENGINEER_PROXY"):
                    os.environ.pop(k, None)
                self.assertEqual(llm_cfg.get_engineer_model(), "")
                self.assertEqual(llm_cfg.get_engineer_effort(), "default")
                self.assertEqual(llm_cfg.get_engineer_net_mode(), "direct")
                self.assertEqual(llm_cfg.save_engineer_model("sonnet"), "sonnet")
                self.assertEqual(llm_cfg.save_engineer_effort("medium"), "medium")
                self.assertEqual(llm_cfg.save_engineer_effort("bogus"), "default")
                self.assertEqual(llm_cfg.save_engineer_net_mode("friday_proxy"), "friday_proxy")
                self.assertEqual(llm_cfg.save_engineer_net_mode("invalid"), "direct")
                self.assertEqual(llm_cfg.save_engineer_proxy("socks5://127.0.0.1:1080"), "socks5://127.0.0.1:1080")
                self.assertEqual(llm_cfg.get_engineer_model(), "sonnet")
                self.assertEqual(llm_cfg.get_engineer_proxy(), "socks5://127.0.0.1:1080")

        # 2. Discover Claude model presets from settings.json without leaking tokens
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "settings.json"
            sp.write_text(
                json.dumps(
                    {
                        "model": "opus[1m]",
                        "env": {
                            "ANTHROPIC_AUTH_TOKEN": "sk-secret-token-never-expose",
                            "ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5.5",
                            "ANTHROPIC_DEFAULT_SONNET_MODEL": "claude-fable-5.1",
                            "ANTHROPIC_DEFAULT_HAIKU_MODEL": "claude-opus-4.7",
                        },
                    }
                ),
                encoding="utf-8",
            )
            presets = eng.discover_claude_model_presets(sp)
            joined = json.dumps(presets, ensure_ascii=False)
            self.assertIn("claude-opus-5.5", joined)
            self.assertIn("claude-fable-5.1", joined)
            self.assertIn("claude-opus-4.7", joined)
            self.assertNotIn("sk-secret-token", joined)

        # 3. _build_cli_command appends --model and --effort cleanly per backend
        cc_cmd, _ = eng._build_cli_command("claude_code", "claude.exe", "do", smoke_test=False, model="sonnet", effort="medium")
        self.assertIn("--model", cc_cmd)
        self.assertEqual(cc_cmd[cc_cmd.index("--model") + 1], "sonnet")
        self.assertIn("--effort", cc_cmd)
        self.assertEqual(cc_cmd[cc_cmd.index("--effort") + 1], "medium")

        cx_cmd, _ = eng._build_cli_command("codex", "codex.exe", "do", model="o4-mini", effort="low")
        self.assertIn("--model", cx_cmd)
        self.assertEqual(cx_cmd[cx_cmd.index("--model") + 1], "o4-mini")
        self.assertIn('model_reasoning_effort="low"', cx_cmd)

        gm_cmd, _ = eng._build_cli_command("gemini_cli", "gemini.exe", "do", model="gemini-2.5-flash")
        self.assertIn("--model", gm_cmd)
        self.assertEqual(gm_cmd[gm_cmd.index("--model") + 1], "gemini-2.5-flash")

        # 4. _build_cli_env handles direct, friday_proxy, and custom cleanly
        with patch.dict(os.environ, {"HTTPS_PROXY": "http://stale:9999"}, clear=False):
            env_dir = eng._build_cli_env("direct", "http://custom:8080")
            self.assertNotIn("HTTPS_PROXY", env_dir)

            with (
                patch.object(eng, "get_proxy_url", return_value="socks5://127.0.0.1:1081"),
                patch("friday.network.ensure_local_proxy_running", return_value=True) as m_up,
            ):
                env_fp = eng._build_cli_env("friday_proxy")
                m_up.assert_called_once_with("socks5://127.0.0.1:1081")
                self.assertEqual(env_fp.get("HTTPS_PROXY"), "socks5://127.0.0.1:1081")
                self.assertEqual(env_fp.get("ALL_PROXY"), "socks5://127.0.0.1:1081")

            env_cu = eng._build_cli_env("custom", "http://127.0.0.1:7890")
            self.assertEqual(env_cu.get("HTTP_PROXY"), "http://127.0.0.1:7890")
            self.assertEqual(env_cu.get("HTTPS_PROXY"), "http://127.0.0.1:7890")

        # 5. test_engineer_backend adds helpful proxy hint when direct mode fails on region/network block
        with (
            patch.object(eng, "detect_engineer_backends", return_value={"claude_code": {"available": True, "path": "claude.exe", "label": "Claude Code"}, "builtin": {"available": True, "path": "", "label": "Builtin"}}),
            patch.object(eng, "get_engineer_net_mode", return_value="direct"),
            patch.object(eng.EngineerWorker, "ask", side_effect=RuntimeError("403 Country/region not supported")),
        ):
            t_fail = eng.test_engineer_backend("claude_code")
        self.assertFalse(t_fail["ok"])
        self.assertIn("Через Xray / прокси Пятницы", t_fail["error"])


if __name__ == "__main__":
    unittest.main()
