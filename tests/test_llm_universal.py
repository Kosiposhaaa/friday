"""Tests for Stage 3: Single-source tool schemas, dynamic google_mail, Ollama /api/chat + num_ctx,
budgeted compact prompt, security coercion, zero cloud privacy leak, and zero false Gemini stubs."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


class LlmUniversalTests(unittest.TestCase):
    def test_tool_schema_parity_and_plugin_gating(self) -> None:
        from friday.core import plugin_manager as pm_mod
        from friday.core import tool_specs
        from friday.core import tools_facade as tf
        from friday.core.tool_handlers.registry import list_facade_entries

        # Reset plugin manager to all-enabled state for parity check
        with patch.object(pm_mod, "is_plugin_enabled", return_value=True), patch.object(
            tool_specs, "is_plugin_enabled", return_value=True
        ), patch.object(tf, "is_plugin_enabled", return_value=True), patch.object(
            tf, "is_google_mail_configured", return_value=True
        ):
            tools = tf.get_active_facade_tools()
            schemas = tool_specs.build_openai_tools_schema(tools)
            by_name = {s["function"]["name"]: s["function"] for s in schemas}

            for fn in tools:
                fname = fn.__name__
                self.assertIn(fname, by_name)
                fspec = by_name[fname]
                act_prop = fspec["parameters"]["properties"]["action"]
                entries = [e for e in list_facade_entries(fname).get(fname, []) if not e.is_alias]
                expected_actions = [e.action for e in entries]
                self.assertEqual(act_prop.get("enum"), expected_actions, f"Enum drift in {fname}")
                for act in expected_actions:
                    self.assertIn(act, fspec["description"], f"Action {act} missing from {fname} doc")

            # Explicitly assert previously missing high-value actions are present
            sys_actions = by_name["system"]["parameters"]["properties"]["action"]["enum"]
            for req in ("engineer_run", "engineer_status", "delegate_task", "cron_add", "scene_save", "undo_last"):
                self.assertIn(req, sys_actions)
            self.assertIn("find_saved", by_name["browser"]["parameters"]["properties"]["action"]["enum"])
            self.assertIn("play_music", by_name["media"]["parameters"]["properties"]["action"]["enum"])
            self.assertIn("fill_form", by_name["browser"]["parameters"]["properties"]["action"]["enum"])
            self.assertIn("record_start", by_name["presets"]["parameters"]["properties"]["action"]["enum"])
            self.assertIn("call_mission", by_name["ayugram"]["parameters"]["properties"]["action"]["enum"])
            self.assertIn("recall_search", by_name["memory"]["parameters"]["properties"]["action"]["enum"])
            self.assertIn("google_mail", by_name)

        # Disabling local_recall removes recall_* from memory schema immediately
        with patch.object(
            tool_specs, "is_plugin_enabled", side_effect=lambda pid: pid != "local_recall"
        ), patch.object(tf, "is_plugin_enabled", return_value=True), patch.object(
            tf, "is_google_mail_configured", return_value=False
        ):
            schemas_no_recall = tool_specs.build_openai_tools_schema(tf.get_active_facade_tools())
            mem_fn = next(s["function"] for s in schemas_no_recall if s["function"]["name"] == "memory")
            self.assertNotIn("recall_search", mem_fn["parameters"]["properties"]["action"]["enum"])

    def test_dynamic_google_mail_facade_exposure(self) -> None:
        from friday.core import tools_facade as tf

        with (
            patch.object(tf, "is_plugin_enabled", return_value=True),
            patch.object(tf, "google_auth_status", return_value={"authenticated": False}),
            patch.object(tf, "list_imap_accounts", return_value=[]),
        ):
            self.assertFalse(tf.is_google_mail_configured())
            names = [f.__name__ for f in tf.get_active_facade_tools()]
            self.assertEqual(len(names), 7)
            self.assertNotIn("google_mail", names)

        with (
            patch.object(tf, "is_plugin_enabled", return_value=True),
            patch.object(tf, "google_auth_status", return_value={"authenticated": True}),
            patch.object(tf, "list_imap_accounts", return_value=[]),
        ):
            self.assertTrue(tf.is_google_mail_configured())
            names = [f.__name__ for f in tf.get_active_facade_tools()]
            self.assertIn("google_mail", names)
            self.assertEqual(len(names), 8)

    def test_budgeted_compact_prompt_retains_critical_sections(self) -> None:
        from friday.core.agent_prompts import build_compact_tool_prompt

        fake_agent_ru = SimpleNamespace(
            _current_user_text="сделай красивый сайт для кофейни",
            _rolling_summary="Ранее обсуждали дизайн.",
            _recent_action_notes=["system:pc_status -> ok"],
        )
        prompt_ru = build_compact_tool_prompt(fake_agent_ru, char_budget=4800)
        self.assertIn("engineer_run", prompt_ru)
        self.assertIn("recall_search", prompt_ru)
        self.assertIn("Текущая дата и время", prompt_ru)
        self.assertIn("НИКОГДА не ври", prompt_ru)

        fake_agent_en = SimpleNamespace(
            _current_user_text="make a landing page for coffee shop",
            _rolling_summary="",
            _recent_action_notes=[],
        )
        prompt_en = build_compact_tool_prompt(fake_agent_en, char_budget=4800)
        self.assertIn("engineer_run", prompt_en)
        self.assertIn("Current local date/time", prompt_en)
        self.assertIn("TURN LANGUAGE LOCK", prompt_en)

    def test_ollama_native_api_chat_and_num_ctx(self) -> None:
        from friday.core import openai_compat as oc

        oc.reset_openai_compat_http_client()
        seen: list[tuple[str, dict]] = []

        class _FakeOllamaNative:
            def post(self, url, headers=None, json=None, timeout=None):
                seen.append((url, dict(json or {})))
                return SimpleNamespace(
                    status_code=200,
                    json=lambda: {
                        "model": "qwen2.5:14b",
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {"function": {"name": "system", "arguments": {"action": "pc_status"}}}
                            ],
                        },
                    },
                )

        with (
            patch.object(oc, "_get_client", return_value=_FakeOllamaNative()),
            patch.object(oc, "get_ollama_num_ctx", return_value=0),
        ):
            res_tools = oc.openai_compat_chat_completion(
                [{"role": "user", "content": "статус пк"}],
                tools=[{"type": "function", "function": {"name": "system"}}],
                base_url="http://127.0.0.1:11434/v1",
                api_key="",
                model="qwen2.5:14b",
            )
            res_chat = oc.openai_compat_chat_completion(
                [{"role": "user", "content": "привет"}],
                tools=None,
                base_url="http://127.0.0.1:11434/v1",
                api_key="",
                model="qwen2.5:14b",
            )

        self.assertEqual(seen[0][0], "http://127.0.0.1:11434/api/chat")
        self.assertEqual(seen[0][1]["options"]["num_ctx"], 16384)
        self.assertIs(seen[0][1]["stream"], False)
        self.assertIs(seen[0][1]["think"], False)
        self.assertTrue(res_tools["ok"])
        self.assertEqual(res_tools["tool_calls"][0]["function"]["name"], "system")
        self.assertEqual(json.loads(res_tools["tool_calls"][0]["function"]["arguments"]), {"action": "pc_status"})

        self.assertEqual(seen[1][0], "http://127.0.0.1:11434/api/chat")
        self.assertEqual(seen[1][1]["options"]["num_ctx"], 8192)

        with (
            patch.object(oc, "_get_client", return_value=_FakeOllamaNative()),
            patch.object(oc, "get_ollama_num_ctx", return_value=32768),
        ):
            oc.openai_compat_chat_completion(
                [{"role": "user", "content": "тест"}],
                tools=[{"type": "function", "function": {"name": "system"}}],
                base_url="http://127.0.0.1:11434/v1",
                api_key="",
                model="qwen2.5:14b",
            )
        self.assertEqual(seen[2][1]["options"]["num_ctx"], 32768)

    def test_coerce_tool_args_bool_false_and_valid_json_truncation(self) -> None:
        from friday.core import openai_compat as oc

        def _dummy_fn(action: str, confirmed: bool = False, seconds: float = 1.0) -> dict:
            return {"action": action, "confirmed": confirmed, "seconds": seconds}

        args, err = oc._coerce_tool_args(
            _dummy_fn,
            json.dumps({"action": "engineer_run", "confirmed": "false", "seconds": "5", "bogus_kwarg": 1}),
        )
        self.assertIsNone(err)
        self.assertIsNotNone(args)
        assert args is not None
        self.assertIs(args["confirmed"], False)
        self.assertEqual(args["seconds"], 5.0)
        self.assertNotIn("bogus_kwarg", args)

        bad_args, bad_err = oc._coerce_tool_args(_dummy_fn, "{not valid json")
        self.assertIsNone(bad_args)
        self.assertIn("Invalid JSON", bad_err or "")

        big = {"status": "ok", "text": "я" * 6000, "error": "partial_warning"}
        truncated = oc._truncate_tool_result_json(big, max_chars=3600)
        self.assertLessEqual(len(truncated), 3600)
        parsed = json.loads(truncated)
        self.assertIsInstance(parsed, dict)

    def test_zero_false_gemini_stub_and_zero_cloud_leak_on_openai_compat_failure(self) -> None:
        from friday import config as cfg
        from friday.core import agent as ag_mod
        from friday.core import groq_runner as gr_mod
        from friday.core import openai_compat as oc

        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / ".env"
            saved_env = dict(os.environ)
            try:
                with patch.object(cfg, "ENV_PATH", env_file):
                    cfg.save_llm_provider("openai_compat")
                    cfg.save_openai_compat_preset("ollama")
                    cfg.save_openai_compat_base_url("http://127.0.0.1:11434/v1")
                    cfg.save_openai_compat_model("qwen3:8b")
                    cfg.save_openai_compat_api_key("")
                    cfg.save_groq_api_key("gsk_should_never_be_called")

                    agent = ag_mod.FridayAgent(api_key="", persist_history=False)
                    compat_calls = 0

                    def _fail_compat(*_a, **_kw):
                        nonlocal compat_calls
                        compat_calls += 1
                        return {
                            "ok": False,
                            "error_kind": "connect_error",
                            "error": "ConnectError: connection refused",
                            "model": "qwen3:8b",
                        }

                    with (
                        patch.object(oc, "openai_compat_chat_completion", side_effect=_fail_compat),
                        patch.object(gr_mod, "groq_chat_completion", side_effect=AssertionError("Cloud Groq leak!")),
                        patch.object(ag_mod, "try_fast_route", return_value=None),
                    ):
                        # 1. Direct chat query -> called ONCE, zero Gemini stub, zero cloud leak
                        reply_chat = agent.ask("привет")
                        self.assertEqual(compat_calls, 1)
                        self.assertNotIn("API-ключ Gemini", reply_chat)
                        self.assertIn("11434", reply_chat)

                        # 2. Tool query -> called ONCE, zero Gemini stub, zero cloud leak
                        compat_calls = 0
                        reply_tool = agent.ask("сделай сайт для кофейни")
                        self.assertEqual(compat_calls, 1)
                        self.assertNotIn("API-ключ Gemini", reply_tool)
                        self.assertIn("11434", reply_tool)

                        # 3. Vision query on compat -> never claims "Gemini API не подключён"
                        reply_vis = agent.ask("что здесь?", images=[(b"\xff\xd8\xff\xd9", "image/jpeg")])
                        self.assertNotIn("Gemini API не подключён", reply_vis)
            finally:
                os.environ.clear()
                os.environ.update(saved_env)


if __name__ == "__main__":
    unittest.main()
