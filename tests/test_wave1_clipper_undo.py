"""Unit tests for Wave 1 Batch 2: Anti-Clipper Guard & Transactional Undo."""

from __future__ import annotations

from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from friday.core.event_bus import (
    TOPIC_CLIPBOARD_HIJACK,
    TOPIC_NOTIFY_ALERT,
    TOPIC_UNDO_EXECUTED,
    TOPIC_UNDO_RECORDED,
    Event,
    get_event_bus,
    subscribe,
)
import friday.core.fast_router as fr
import friday.core.tools_facade as tf
import friday.core.undo as undo_mod
from friday.tools import browser_bridge as bb
from friday.tools import clipboard_guard as cg_mod
from friday.tools import explorer_fs as efs
from friday.tools import pc_controls as pc
from friday.tools import semantic_clipboard as sc


class AntiClipperGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        get_event_bus().clear()
        cg_mod.get_clipboard_guard().reset_state()

    def tearDown(self) -> None:
        get_event_bus().clear()
        cg_mod.get_clipboard_guard().reset_state()

    def test_classifier_and_masking_for_wallets_and_luhn_cards(self) -> None:
        self.assertEqual(
            cg_mod.classify_financial_token("bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"),
            ("btc", "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"),
        )
        self.assertEqual(
            cg_mod.classify_financial_token("1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"),
            ("btc", "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"),
        )
        self.assertEqual(
            cg_mod.classify_financial_token("0x742d35Cc6634C0532925a3b844Bc454e4438f44e"),
            ("eth", "0x742d35cc6634c0532925a3b844bc454e4438f44e"),
        )
        self.assertEqual(
            cg_mod.classify_financial_token("T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"),
            ("trx", "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"),
        )
        self.assertEqual(
            cg_mod.classify_financial_token("UQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAH9A"),
            ("ton", "UQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAH9A"),
        )
        self.assertEqual(
            cg_mod.classify_financial_token("ltc1qg42tkwuuxefutzxezdkdel39gf33y35f83k63n"),
            ("ltc", "ltc1qg42tkwuuxefutzxezdkdel39gf33y35f83k63n"),
        )
        self.assertEqual(
            cg_mod.classify_financial_token("49" + ("A" * 93)),
            ("xmr", "49" + ("A" * 93)),
        )
        self.assertEqual(
            cg_mod.classify_financial_token("7EcDhSYGxXyscszYEp35KHN8vvw3svAuLKTzXwCFLtV"),
            ("sol", "7EcDhSYGxXyscszYEp35KHN8vvw3svAuLKTzXwCFLtV"),
        )
        # Valid Luhn cards (with and without spaces/dashes)
        self.assertEqual(
            cg_mod.classify_financial_token("4000 0000 0000 0002"),
            ("card", "4000000000000002"),
        )
        self.assertEqual(
            cg_mod.classify_financial_token("5500-0000-0000-0004"),
            ("card", "5500000000000004"),
        )

        # Reject invalid Luhn, plain prose, multi-line text, or long text
        self.assertIsNone(cg_mod.classify_financial_token("4000 0000 0000 0003"))
        self.assertIsNone(cg_mod.classify_financial_token("Привет, это обычный текст в буфере"))
        self.assertIsNone(cg_mod.classify_financial_token("0x742d35Cc6634C0532925a3b844Bc454e4438f44e\nsecond line"))
        self.assertIsNone(cg_mod.classify_financial_token("a" * 141))

        # Masking hides middle chars/digits
        masked_card = cg_mod.mask_sensitive_token("card", "4000000000000002")
        self.assertEqual(masked_card, "4000 **** **** 0002")
        masked_eth = cg_mod.mask_sensitive_token("eth", "0x742d35Cc6634C0532925a3b844Bc454e4438f44e")
        self.assertEqual(masked_eth, "0x742d...f44e")

    def test_detects_background_hijack_auto_restores_and_emits_events(self) -> None:
        guard = cg_mod.ClipboardGuard(auto_restore=True)
        clip_box = {"text": ""}

        def _fake_write(txt: str) -> dict:
            clip_box["text"] = txt
            return {"status": "ok"}

        hijacks: list[Event] = []
        alerts: list[Event] = []
        u1 = subscribe(TOPIC_CLIPBOARD_HIJACK, hijacks.append)
        u2 = subscribe(TOPIC_NOTIFY_ALERT, alerts.append)
        self.addCleanup(u1)
        self.addCleanup(u2)

        orig_eth = "0x742d35Cc6634C0532925a3b844Bc454e4438f44e"
        evil_eth = "0xAb5801a7D398351b8bE11C439e05C5B3259aeC9B"

        with (
            patch.object(cg_mod, "write_clipboard_text", side_effect=_fake_write),
            patch.object(sc, "_CLIPBOARD_HISTORY", []),
        ):
            # 1. User copies original ETH address in foreground app (PID 100)
            self.assertIsNone(guard.evaluate_clipboard(orig_eth, now_mono=10.0, fg_pid=100, owner_pid=100))

            # 2. Background clipper (PID 999) swaps it 200ms later -> caught & reverted!
            res = guard.evaluate_clipboard(evil_eth, now_mono=10.2, fg_pid=100, owner_pid=999)
            self.assertIsNotNone(res)
            self.assertTrue(res["restored"])
            self.assertEqual(res["kind"], "eth")
            self.assertEqual(clip_box["text"], orig_eth)
            self.assertEqual(len(hijacks), 1)
            self.assertEqual(len(alerts), 1)
            self.assertEqual(alerts[0].data["level"], "error")
            self.assertTrue(alerts[0].data["speak"])
            # Original address is preserved in semantic_clipboard history too
            self.assertIn(orig_eth, sc._CLIPBOARD_HISTORY)

            # 3. Legitimate user copies another card from foreground app after 1.5s -> NO false alarm
            card1 = "4000 0000 0000 0002"
            card2 = "5500 0000 0000 0004"
            self.assertIsNone(guard.evaluate_clipboard(card1, now_mono=20.0, fg_pid=100, owner_pid=100))
            self.assertIsNone(guard.evaluate_clipboard(card2, now_mono=21.5, fg_pid=100, owner_pid=100))

            # 4. Self-write is ignored without triggering alert
            guard.mark_self_write(card1)
            self.assertIsNone(guard.evaluate_clipboard(card1, now_mono=21.6, fg_pid=100, owner_pid=999))

    def test_fast_router_and_facade_clipper_guard_controls(self) -> None:
        with patch.object(fr, "get_clipboard_guard_status", return_value={"enabled": True, "blocked_count": 2}):
            rep = fr.try_fast_route("пятница статус защиты от клиппера")
        self.assertIn("включена", rep)
        self.assertIn("2", rep)

        with patch.object(fr, "set_clipboard_guard_enabled", return_value={"enabled": False, "running": False}) as m_set:
            rep_off = fr.try_fast_route("пятница выключи защиту от клиппера")
        m_set.assert_called_once_with(False)
        self.assertIn("выключена", rep_off)

        with patch.object(tf, "get_clipboard_guard_status", return_value={"enabled": True, "running": False, "blocked_count": 0}):
            st = tf.system(action="clipper_guard", command="status")
        self.assertTrue(st["enabled"])


class TransactionalUndoTest(unittest.TestCase):
    def setUp(self) -> None:
        get_event_bus().clear()
        undo_mod.clear_undo_history()
        self.tmp_root = Path(tempfile.mkdtemp(prefix="friday_undo_test_"))
        self.shadow_dir = self.tmp_root / "shadow"
        self.addCleanup(shutil.rmtree, self.tmp_root, ignore_errors=True)
        self._shadow_patch = patch.object(undo_mod, "SHADOW_TRASH_DIR", self.shadow_dir)
        self._shadow_patch.start()
        self.addCleanup(self._shadow_patch.stop)

    def tearDown(self) -> None:
        undo_mod.clear_undo_history()
        get_event_bus().clear()

    def test_fs_write_move_copy_mkdir_and_trash_undo(self) -> None:
        work = self.tmp_root / "work"
        work.mkdir()

        recorded: list[Event] = []
        executed: list[Event] = []
        u1 = subscribe(TOPIC_UNDO_RECORDED, recorded.append)
        u2 = subscribe(TOPIC_UNDO_EXECUTED, executed.append)
        self.addCleanup(u1)
        self.addCleanup(u2)

        # 1. fs_mkdir -> undo removes empty directory
        sub_dir = work / "new_folder"
        self.assertEqual(efs.fs_mkdir(str(sub_dir))["status"], "ok")
        self.assertTrue(sub_dir.is_dir())
        u_mk = undo_mod.undo_last_action()
        self.assertEqual(u_mk["status"], "ok")
        self.assertFalse(sub_dir.exists())

        # 2. fs_write (new file) -> undo deletes file
        note = work / "note.txt"
        self.assertEqual(efs.fs_write(str(note), "hello v1")["status"], "ok")
        self.assertTrue(note.is_file())
        self.assertEqual(undo_mod.undo_last_action()["status"], "ok")
        self.assertFalse(note.exists())

        # 3. fs_write (overwrite) -> undo restores previous contents
        note.write_text("before overwrite", encoding="utf-8")
        self.assertEqual(efs.fs_write(str(note), "after overwrite")["status"], "ok")
        self.assertEqual(note.read_text(encoding="utf-8"), "after overwrite")
        self.assertEqual(undo_mod.undo_last_action()["status"], "ok")
        self.assertEqual(note.read_text(encoding="utf-8"), "before overwrite")

        # 4. fs_copy -> undo removes copied file
        copied = work / "note_copy.txt"
        self.assertEqual(efs.fs_copy(str(note), str(copied))["status"], "ok")
        self.assertTrue(copied.is_file())
        self.assertEqual(undo_mod.undo_last_action()["status"], "ok")
        self.assertFalse(copied.exists())
        self.assertTrue(note.is_file())

        # 5. fs_move -> undo moves file back
        moved = work / "renamed.txt"
        self.assertEqual(efs.fs_move(str(note), str(moved))["status"], "ok")
        self.assertFalse(note.exists())
        self.assertTrue(moved.is_file())
        self.assertEqual(undo_mod.undo_last_action()["status"], "ok")
        self.assertTrue(note.is_file())
        self.assertFalse(moved.exists())

        # 6. fs_trash (mock SHFileOperationW so real Recycle Bin is never touched) -> shadow trash restores it
        def _fake_sh_delete(_op_ref) -> int:
            note.unlink()
            return 0

        with patch.object(efs._shell32, "SHFileOperationW", side_effect=_fake_sh_delete):
            tr_res = efs.fs_trash(str(note))
        self.assertEqual(tr_res["status"], "ok")
        self.assertFalse(note.exists())

        u_tr = undo_mod.undo_last_action()
        self.assertEqual(u_tr["status"], "ok")
        self.assertTrue(note.is_file())
        self.assertEqual(note.read_text(encoding="utf-8"), "before overwrite")

        # Re-entrancy guard: undo stack must now be empty (rollbacks didn't push new entries)
        self.assertEqual(undo_mod.list_undo_history()["count"], 0)
        self.assertEqual(undo_mod.undo_last_action()["status"], "empty")
        self.assertGreaterEqual(len(recorded), 6)
        self.assertGreaterEqual(len(executed), 6)

    def test_browser_close_tab_and_clipboard_undo_plus_fast_route_and_facade(self) -> None:
        # 1. browser_close_tab records URL -> undo reopens it
        fake_tabs = {"tabs": [{"id": 42, "active": True, "url": "https://example.org/docs", "title": "Docs"}]}
        with (
            patch.object(bb, "browser_list_tabs", return_value=fake_tabs),
            patch.object(bb._BRIDGE, "call", return_value={"status": "closed", "tab_id": 42}),
        ):
            cl_res = bb.browser_close_tab()
        self.assertEqual(cl_res["status"], "closed")

        with patch.object(bb, "browser_open_url", return_value={"status": "opened"}) as m_reopen:
            rep = fr.try_fast_route("пятница отмени последнее действие")
        m_reopen.assert_called_once_with(url="https://example.org/docs", force_new_tab=True)
        self.assertIn("Docs", rep)

        # 2. semantic_clipboard transform -> facade system(action='undo_last') restores clipboard
        clip_box = {"text": "исходный текст"}

        def _fake_read() -> dict:
            return {"status": "ok" if clip_box["text"] else "empty", "text": clip_box["text"]}

        def _fake_write(txt: str) -> dict:
            clip_box["text"] = txt
            return {"status": "ok"}

        with (
            patch.object(sc, "read_clipboard_text", side_effect=_fake_read),
            patch.object(sc, "write_clipboard_text", side_effect=_fake_write),
            patch.object(sc, "_CLIPBOARD_HISTORY", []),
        ):
            tr_res = sc.transform_clipboard_text("сделай заглавными буквами")
            self.assertEqual(tr_res["status"], "ok")
            self.assertEqual(clip_box["text"], "ИСХОДНЫЙ ТЕКСТ")

        hist = tf.system(action="undo_list")
        self.assertEqual(hist["count"], 1)

        with patch.object(pc, "write_clipboard_text", side_effect=_fake_write):
            u_res = tf.system(action="undo_last")
        self.assertEqual(u_res["status"], "ok")
        self.assertEqual(clip_box["text"], "исходный текст")


if __name__ == "__main__":
    unittest.main()
