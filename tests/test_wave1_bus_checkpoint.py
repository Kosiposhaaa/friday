"""Unit tests for Wave 1 Batch 1: Event Bus & Voice Git / Project Checkpoint."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

import friday.core.confirm_gate as cg
from friday.core.event_bus import (
    TOPIC_CHECKPOINT_CREATED,
    TOPIC_CHECKPOINT_ROLLED_BACK,
    TOPIC_CONFIRM_CLEAR,
    TOPIC_CONFIRM_OPEN,
    TOPIC_CONFIRM_RESOLVED,
    Event,
    EventBus,
    get_event_bus,
    recent_events,
    subscribe,
)
import friday.core.fast_router as fr
import friday.core.tools_facade as tf
import friday.tools.checkpoint as cp


def _rmtree_force(path: Path) -> None:
    def _on_err(func, p, _exc_info) -> None:
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception:
            pass

    if path.exists():
        shutil.rmtree(path, onerror=_on_err)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=True,
    )


class EventBusTest(unittest.TestCase):
    def setUp(self) -> None:
        get_event_bus().clear()
        cg.set_confirm_ui_callbacks(None, None)

    def tearDown(self) -> None:
        get_event_bus().clear()
        cg.set_confirm_ui_callbacks(None, None)

    def test_subscribe_emit_wildcards_once_and_unsubscribe(self) -> None:
        bus = EventBus(history_size=5)
        seen_exact: list[Event] = []
        seen_prefix: list[Event] = []
        seen_all: list[Event] = []
        seen_once: list[Event] = []

        unsub_exact = bus.subscribe("tool.step", seen_exact.append)
        bus.subscribe("tool.*", seen_prefix.append)
        bus.subscribe("*", seen_all.append)
        bus.subscribe("tool.step", seen_once.append, once=True)

        bus.emit("tool.step", {"name": "first"}, source="test")
        bus.emit("tool.error", {"msg": "boom"}, source="test")
        bus.emit("voice.status", {"status": "idle"}, source="voice")

        self.assertEqual(len(seen_exact), 1)
        self.assertEqual(seen_exact[0].data["name"], "first")
        self.assertEqual(len(seen_once), 1)
        self.assertEqual([e.topic for e in seen_prefix], ["tool.step", "tool.error"])
        self.assertEqual(len(seen_all), 3)

        # Idempotent unsubscribe
        unsub_exact()
        unsub_exact()
        bus.emit("tool.step", {"name": "second"})
        self.assertEqual(len(seen_exact), 1)
        self.assertTrue(bus.unsubscribe("tool.*", seen_prefix.append))
        self.assertFalse(bus.unsubscribe("tool.*", seen_prefix.append))

    def test_fault_isolation_history_ring_and_thread_safety(self) -> None:
        bus = EventBus(history_size=4)
        good_hits: list[str] = []

        def _bad(_ev: Event) -> None:
            raise RuntimeError("subscriber crashed")

        bus.subscribe("a.*", _bad)
        bus.subscribe("a.*", lambda ev: good_hits.append(ev.topic))

        for i in range(6):
            bus.emit(f"a.ev{i}", {"i": i})
        bus.emit("b.other", {})

        self.assertEqual(len(good_hits), 6)
        hist = bus.recent()
        self.assertEqual(len(hist), 4)
        self.assertEqual([e.topic for e in hist], ["a.ev3", "a.ev4", "a.ev5", "b.other"])
        self.assertEqual([e.topic for e in bus.recent("a.*")], ["a.ev3", "a.ev4", "a.ev5"])

        # Concurrent emitters & subscribers
        bus2 = EventBus(history_size=200)
        counter = {"n": 0}
        lock = threading.Lock()

        def _inc(_ev: Event) -> None:
            with lock:
                counter["n"] += 1

        bus2.subscribe("tick.*", _inc)

        def _worker(tid: int) -> None:
            for j in range(25):
                bus2.emit("tick.ping", {"tid": tid, "j": j})

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=5.0)
        self.assertEqual(counter["n"], 100)

    def test_confirm_gate_emits_bus_events(self) -> None:
        topics: list[str] = []
        unsub = subscribe("confirm.*", lambda ev: topics.append(ev.topic))
        self.addCleanup(unsub)

        def _auto_approve(rec: dict) -> None:
            threading.Thread(
                target=lambda: cg.resolve_confirmation(rec["id"], approved=True),
                daemon=True,
            ).start()

        cg.set_confirm_ui_callbacks(on_open=_auto_approve, on_clear=lambda _id: None)
        res = cg.request_confirmation("checkpoint_rollback", "Откатить?", detail="HEAD~1", timeout_sec=5.0)
        self.assertTrue(res["approved"])
        self.assertEqual(topics, [TOPIC_CONFIRM_OPEN, TOPIC_CONFIRM_RESOLVED, TOPIC_CONFIRM_CLEAR])


class CheckpointTest(unittest.TestCase):
    def setUp(self) -> None:
        get_event_bus().clear()
        cg.set_confirm_ui_callbacks(None, None)

    def tearDown(self) -> None:
        get_event_bus().clear()
        cg.set_confirm_ui_callbacks(None, None)

    def _make_temp_dir(self) -> Path:
        p = Path(tempfile.mkdtemp(prefix="friday_cp_test_"))
        self.addCleanup(_rmtree_force, p)
        return p

    def _init_git_repo(self) -> Path:
        repo = self._make_temp_dir()
        _git(repo, "init")
        _git(repo, "config", "user.name", "Test User")
        _git(repo, "config", "user.email", "test@example.com")
        (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
        _git(repo, "add", "app.py")
        _git(repo, "commit", "-m", "initial commit")
        return repo

    def test_git_checkpoint_create_skips_secrets_and_handles_clean_tree(self) -> None:
        repo = self._init_git_repo()
        (repo / "app.py").write_text("print('v2')\n", encoding="utf-8")
        (repo / "notes.txt").write_text("hello", encoding="utf-8")
        (repo / ".env").write_text("GEMINI_API_KEY=supersecret\n", encoding="utf-8")

        events: list[Event] = []
        unsub = subscribe(TOPIC_CHECKPOINT_CREATED, events.append)
        self.addCleanup(unsub)

        res = cp.create_checkpoint(project=str(repo), label="перед правкой")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["mode"], "git")
        self.assertEqual(res["label"], "перед правкой")
        self.assertIn(".env", res["skipped_sensitive"])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].data["commit"], res["commit"])

        # Secret .env must NOT be tracked in git!
        tracked = _git(repo, "ls-files").stdout.splitlines()
        self.assertIn("app.py", tracked)
        self.assertIn("notes.txt", tracked)
        self.assertNotIn(".env", tracked)

        # Clean tree (only untracked .env remains, which is blocked by security policy)
        clean_res = cp.create_checkpoint(project=str(repo), label="второй")
        self.assertEqual(clean_res["status"], "clean")

        listed = cp.list_checkpoints(project=str(repo))
        self.assertEqual(listed["status"], "ok")
        self.assertEqual(len(listed["checkpoints"]), 1)
        self.assertEqual(listed["checkpoints"][0]["label"], "перед правкой")

    def test_git_rollback_requires_confirm_gate_and_stashes_dirty_changes(self) -> None:
        repo = self._init_git_repo()
        (repo / "app.py").write_text("print('checkpoint_v2')\n", encoding="utf-8")
        cp_res = cp.create_checkpoint(project=str(repo), label="стабильная версия")
        self.assertEqual(cp_res["status"], "ok")
        cp_sha = cp_res["commit"]

        # Dirty edits + new untracked file after checkpoint
        (repo / "app.py").write_text("print('broken_wip')\n", encoding="utf-8")
        (repo / "wip.txt").write_text("draft work", encoding="utf-8")

        # 1. Denied by confirm_gate (including facade with confirmed=True) -> NO reset, NO stash!
        with patch.object(cp, "request_confirmation", return_value={"approved": False}) as m_gate:
            blocked = tf.system(action="git_rollback", path=str(repo), confirmed=True)
        self.assertEqual(blocked["status"], "needs_confirmation")
        self.assertEqual(blocked["blocked_by"], "confirm_gate")
        m_gate.assert_called_once()
        self.assertEqual((repo / "app.py").read_text(encoding="utf-8"), "print('broken_wip')\n")
        self.assertTrue((repo / "wip.txt").exists())
        self.assertEqual(_git(repo, "stash", "list").stdout.strip(), "")

        # 2. Approved -> stashes WIP (including untracked wip.txt) and resets to checkpoint
        roll_events: list[Event] = []
        unsub = subscribe(TOPIC_CHECKPOINT_ROLLED_BACK, roll_events.append)
        self.addCleanup(unsub)

        with patch.object(cp, "request_confirmation", return_value={"approved": True}):
            ok_res = cp.rollback_checkpoint(project=str(repo))

        self.assertEqual(ok_res["status"], "ok")
        self.assertEqual(ok_res["commit"], cp_sha)
        self.assertTrue(ok_res["stashed"])
        self.assertIn("friday-safety-before-rollback", ok_res["stash_ref"])
        self.assertEqual((repo / "app.py").read_text(encoding="utf-8"), "print('checkpoint_v2')\n")
        self.assertFalse((repo / "wip.txt").exists())
        self.assertIn("friday-safety-before-rollback", _git(repo, "stash", "list").stdout)
        self.assertEqual(len(roll_events), 1)

        # 3. Clean tree where HEAD is checkpoint -> rolls back to earlier commit when approved
        with patch.object(cp, "request_confirmation", return_value={"approved": True}):
            prev_res = cp.rollback_checkpoint(project=str(repo))
        self.assertEqual(prev_res["status"], "ok")
        self.assertFalse(prev_res["stashed"])
        self.assertEqual((repo / "app.py").read_text(encoding="utf-8"), "print('v1')\n")

    def test_zip_fallback_checkpoint_and_rollback_with_safety_backup(self) -> None:
        proj = self._make_temp_dir()
        (proj / "main.txt").write_text("original content", encoding="utf-8")
        (proj / ".env").write_text("SECRET=123", encoding="utf-8")
        (proj / "node_modules").mkdir()
        (proj / "node_modules" / "pkg.js").write_text("ignored", encoding="utf-8")

        res = cp.create_checkpoint(project=str(proj), label="до изменений")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["mode"], "zip")
        self.assertIn(".env", res["skipped_sensitive"])

        zip_path = proj / cp.ZIP_CHECKPOINTS_DIRNAME / res["zip_file"]
        self.assertTrue(zip_path.is_file())
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = set(zf.namelist())
        self.assertIn("main.txt", names)
        self.assertNotIn(".env", names)
        self.assertFalse(any(n.startswith("node_modules/") for n in names))

        listed = cp.list_checkpoints(project=str(proj))
        self.assertEqual(listed["mode"], "zip")
        self.assertEqual(len(listed["checkpoints"]), 1)

        # Modify file, test confirm_gate block
        (proj / "main.txt").write_text("edited broken content", encoding="utf-8")
        with patch.object(cp, "request_confirmation", return_value={"approved": False}):
            blocked = cp.rollback_checkpoint(project=str(proj))
        self.assertEqual(blocked["status"], "needs_confirmation")
        self.assertEqual((proj / "main.txt").read_text(encoding="utf-8"), "edited broken content")

        # Approve rollback -> creates safety zip + restores original content
        with patch.object(cp, "request_confirmation", return_value={"approved": True}):
            ok_res = cp.rollback_checkpoint(project=str(proj))
        self.assertEqual(ok_res["status"], "ok")
        self.assertEqual(ok_res["mode"], "zip")
        self.assertEqual((proj / "main.txt").read_text(encoding="utf-8"), "original content")
        safety_zip = proj / cp.ZIP_CHECKPOINTS_DIRNAME / ok_res["safety_backup"]
        self.assertTrue(safety_zip.is_file())
        with zipfile.ZipFile(safety_zip, "r") as szf:
            self.assertEqual(szf.read("main.txt").decode("utf-8"), "edited broken content")

    def test_fast_router_voice_checkpoint_commands(self) -> None:
        with patch.object(
            fr,
            "create_checkpoint",
            return_value={"status": "ok", "mode": "git", "project": "jora", "commit": "abc1234", "label": "перед рефакторингом"},
        ) as m_create:
            rep = fr.try_fast_route("пятница сделай чекпоинт перед рефакторингом")
        self.assertIsNotNone(rep)
        self.assertIn("abc1234", rep)
        m_create.assert_called_once_with(project="", label="перед рефакторингом")

        with patch.object(
            fr,
            "create_checkpoint",
            return_value={"status": "ok", "mode": "git", "project": "jora", "commit": "def5678", "label": "перед правками"},
        ) as m_create_proj:
            rep_proj = fr.try_fast_route("пятница сделай чекпоинт проекта jora перед правками")
        self.assertIsNotNone(rep_proj)
        self.assertIn("def5678", rep_proj)
        m_create_proj.assert_called_once_with(project="jora", label="перед правками")

        with patch.object(
            fr,
            "list_checkpoints",
            return_value={
                "status": "ok",
                "mode": "git",
                "project": "jora",
                "checkpoints": [{"commit": "abc1234", "label": "перед рефакторингом"}],
            },
        ) as m_list:
            rep_list = fr.try_fast_route("пятница покажи чекпоинты")
        self.assertIsNotNone(rep_list)
        self.assertIn("abc1234", rep_list)
        m_list.assert_called_once_with(project="", limit=5)

        with patch.object(
            fr,
            "rollback_checkpoint",
            return_value={"status": "ok", "mode": "git", "project": "jora", "commit": "abc1234", "stashed": True},
        ) as m_roll:
            rep_roll = fr.try_fast_route("пятница откати к последнему чекпоинту")
        self.assertIsNotNone(rep_roll)
        self.assertIn("git stash", rep_roll)
        m_roll.assert_called_once_with(project="", target_ref="")

        # Must NOT hijack general action undo onto checkpoint rollback
        with (
            patch.object(fr, "rollback_checkpoint") as m_roll_blocked,
            patch.object(fr, "undo_last_action", return_value={"status": "empty", "message": "Стек пуст."}) as m_undo,
        ):
            rep_undo = fr.try_fast_route("пятница отмени последнее действие")
        m_roll_blocked.assert_not_called()
        m_undo.assert_called_once_with(steps=1)
        self.assertEqual(rep_undo, "Стек пуст.")
        self.assertEqual(recent_events("confirm."), [])


if __name__ == "__main__":
    unittest.main()
