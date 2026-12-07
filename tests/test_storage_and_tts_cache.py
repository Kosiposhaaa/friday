"""Unit tests for shared atomic file writes and bounded LRU TTS cache pruning."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from friday.core.storage_utils import (
    atomic_write_json,
    atomic_write_text,
    migrate_legacy_data_file,
    migrate_legacy_root_data,
)
from friday.voice.tts_dsp import _load_wav, _save_wav, prune_tts_cache


class StorageAndTtsCacheTests(unittest.TestCase):
    def test_atomic_write_json_creates_parents_preserves_utf8_and_leaves_no_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "nested" / "state.json"
            payload = {"greeting": "Привет, Пятница", "count": 42}
            atomic_write_json(target, payload, trailing_newline=True)

            raw = target.read_text(encoding="utf-8")
            self.assertTrue(raw.endswith("\n"))
            self.assertEqual(json.loads(raw), payload)
            leftovers = [p for p in target.parent.iterdir() if p.name != "state.json"]
            self.assertEqual(leftovers, [])

    def test_atomic_write_json_failure_preserves_existing_file_and_cleans_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "state.json"
            atomic_write_json(target, {"ok": True})

            with self.assertRaises(TypeError):
                atomic_write_json(target, {"bad": object()})
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": True})

            with patch("friday.core.storage_utils.os.replace", side_effect=OSError("disk error")):
                with self.assertRaises(OSError):
                    atomic_write_text(target, "corrupted")
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": True})
            self.assertEqual([p.name for p in target.parent.iterdir()], ["state.json"])

    def test_atomic_write_json_concurrent_threads_no_corruption(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "concurrent.json"
            errors: list[BaseException] = []

            def _writer(tid: int) -> None:
                try:
                    for step in range(15):
                        atomic_write_json(target, {"thread": tid, "step": step, "msg": "тест"})
                except BaseException as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=_writer, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)

            self.assertEqual(errors, [])
            parsed = json.loads(target.read_text(encoding="utf-8"))
            self.assertIn("thread", parsed)
            self.assertEqual([p.name for p in target.parent.iterdir()], ["concurrent.json"])

    def test_save_and_load_wav_atomic_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "other" / "clip.wav"
            pcm = (b"\x01\x02\xff\x7f" * 600)
            _save_wav(wav_path, pcm)

            loaded = _load_wav(wav_path)
            self.assertEqual(loaded, pcm)
            self.assertEqual([p.name for p in wav_path.parent.iterdir()], ["clip.wav"])

    def test_prune_tts_cache_enforces_max_files_and_max_bytes_lru(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "tts"
            cache_dir.mkdir(parents=True, exist_ok=True)
            pcm = b"\x10\x20" * 500

            wavs = [cache_dir / f"clip_{i}.wav" for i in range(5)]
            base_ts = time.time() - 1000.0
            for idx, p in enumerate(wavs):
                _save_wav(p, pcm)
                os.utime(p, (base_ts + idx * 10.0, base_ts + idx * 10.0))

            stale_tmp = cache_dir / ".clip_old.tmp"
            stale_tmp.write_bytes(b"partial")
            os.utime(stale_tmp, (base_ts, base_ts))

            stats = prune_tts_cache(cache_dir, max_bytes=10_000_000, max_files=3)
            self.assertEqual(stats["removed"], 2)
            self.assertEqual(stats["remaining"], 3)
            self.assertFalse(stale_tmp.exists())
            self.assertFalse(wavs[0].exists())
            self.assertFalse(wavs[1].exists())
            self.assertTrue(all(p.exists() for p in wavs[2:]))

            one_size = wavs[2].stat().st_size
            stats_bytes = prune_tts_cache(cache_dir, max_bytes=one_size + 10, max_files=10)
            self.assertEqual(stats_bytes["removed"], 2)
            self.assertEqual(stats_bytes["remaining"], 1)
            self.assertFalse(wavs[2].exists())
            self.assertFalse(wavs[3].exists())
            self.assertTrue(wavs[4].exists())

    def test_migrate_legacy_data_file_moves_json_and_sqlite_sidecars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_root = Path(tmp) / "root"
            fake_data = fake_root / "data"
            other_dir = Path(tmp) / "other"
            fake_root.mkdir(parents=True, exist_ok=True)
            other_dir.mkdir(parents=True, exist_ok=True)

            (fake_root / "memory.db").write_bytes(b"SQLITE_MAIN")
            (fake_root / "memory.db-wal").write_bytes(b"SQLITE_WAL")
            (fake_root / "memory.db-shm").write_bytes(b"SQLITE_SHM")
            (fake_root / "routines.json").write_text('{"a": 1}', encoding="utf-8")

            migrated = migrate_legacy_root_data(legacy_root=fake_root, data_dir=fake_data)
            self.assertEqual(migrated, ["memory.db", "routines.json"])
            self.assertEqual((fake_data / "memory.db").read_bytes(), b"SQLITE_MAIN")
            self.assertEqual((fake_data / "memory.db-wal").read_bytes(), b"SQLITE_WAL")
            self.assertEqual((fake_data / "memory.db-shm").read_bytes(), b"SQLITE_SHM")
            self.assertEqual((fake_data / "routines.json").read_text(encoding="utf-8"), '{"a": 1}')
            for name in ("memory.db", "memory.db-wal", "memory.db-shm", "routines.json"):
                self.assertFalse((fake_root / name).exists())

            (fake_root / "routines.json").write_text('{"overwrite": true}', encoding="utf-8")
            migrate_legacy_data_file(fake_data / "routines.json", legacy_root=fake_root, data_dir=fake_data)
            self.assertEqual((fake_data / "routines.json").read_text(encoding="utf-8"), '{"a": 1}')

            migrate_legacy_data_file(other_dir / "routines.json", legacy_root=fake_root, data_dir=fake_data)
            self.assertFalse((other_dir / "routines.json").exists())


if __name__ == "__main__":
    unittest.main()
