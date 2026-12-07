"""Unit and integration tests for lightweight 100%-local FTS5 Recall."""

from __future__ import annotations

import json
import os
import tempfile
import time
import urllib.request
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch


class LocalRecallTest(TestCase):
    def _tmp_db(self) -> tuple[tempfile.TemporaryDirectory[str], Path]:
        td = tempfile.TemporaryDirectory()
        return td, Path(td.name) / "recall_test.db"

    def test_recording_dedup_privacy_blacklist_and_secret_scrubbing(self) -> None:
        from friday.core.recall import clear_recall, is_private_context, record_recall_event, recent_recall

        td, db = self._tmp_db()
        try:
            self.assertTrue(is_private_context("keepassxc.exe", "Passwords", ""))
            self.assertTrue(is_private_context("brave.exe", "Окно инкогнито", "https://ozon.ru"))
            self.assertTrue(is_private_context("brave.exe", "Сбербанк Онлайн", "https://online.sberbank.ru/payments"))
            self.assertTrue(is_private_context("brave.exe", "Озон Банк — Счета", "https://finance.ozon.ru/dashboard"))
            self.assertTrue(is_private_context("brave.exe", "Яндекс Банк", "https://bank.yandex.ru/main"))
            self.assertTrue(is_private_context("brave.exe", "ПСБ", "https://online.psbank.ru/cards"))
            self.assertTrue(is_private_context("brave.exe", "ЮMoney", "https://yoomoney.ru/main"))
            self.assertTrue(is_private_context("brave.exe", "Kaspi", "https://kaspi.kz/"))
            self.assertTrue(is_private_context("brave.exe", "Revolut App", "https://app.revolut.com/home"))
            self.assertTrue(is_private_context("brave.exe", "Chase", "https://secure.chase.com/web/auth/dashboard"))
            self.assertTrue(is_private_context("brave.exe", "Sparkasse", "https://my.unknown-regional-bank.de/home"))
            self.assertTrue(is_private_context("brave.exe", "Личный кабинет — Интернет-банк", "https://example.org/app"))
            self.assertTrue(is_private_context("brave.exe", "Online Banking Dashboard", "https://example.org/app"))
            self.assertTrue(is_private_context("brave.exe", "Оформление заказа", "https://ozon.ru/checkout"))
            self.assertTrue(is_private_context("code.exe", ".env - jora", ""))
            self.assertFalse(is_private_context("brave.exe", "Куртка мужская — OZON", "https://ozon.ru/product/123"))
            self.assertFalse(is_private_context("brave.exe", "Powerbank Xiaomi — OZON", "https://ozon.ru/product/powerbank-20000"))
            self.assertFalse(is_private_context("brave.exe", "GitHub Repo", "https://github.com/user/repo"))

            self.assertEqual(record_recall_event("window", "keepassxc.exe", "My Vault", db_path=db), 0)
            self.assertEqual(
                record_recall_event("browser", "brave.exe", "Сбербанк", url="https://online.sberbank.ru/", db_path=db),
                0,
            )

            now = time.time()
            ev1 = record_recall_event(
                "browser",
                "brave.exe",
                "Куртка мужская кожаная — OZON",
                url="https://ozon.ru/product/kurtka-123",
                snippet="Bearer sk-ant-secret123456789012345 карта 4276 3800 1234 5678",
                ts=now - 10,
                db_path=db,
            )
            ev2 = record_recall_event(
                "browser",
                "brave.exe",
                "Куртка мужская кожаная — OZON",
                url="https://ozon.ru/product/kurtka-123",
                snippet="Коричневая утеплённая кожаная куртка, цена 8490 руб., доставка завтра, карта 4276 3800 1234 5678",
                ts=now,
                db_path=db,
            )
            self.assertEqual(ev1, ev2)
            rec = recent_recall(limit=5, days=2, db_path=db)
            self.assertEqual(len(rec), 1)
            self.assertIn("Коричневая", rec[0]["snippet"])
            self.assertNotIn("4276", rec[0]["snippet"])
            self.assertNotIn("sk-ant-secret", rec[0]["snippet"])
            self.assertIn("[CARD]", rec[0]["snippet"])
            clear_recall(db_path=db)
        finally:
            td.cleanup()

    def test_morphological_alias_temporal_search_and_next_cursor(self) -> None:
        from friday.core.recall import (
            next_recall_candidate,
            record_recall_event,
            search_recall,
        )

        td, db = self._tmp_db()
        try:
            now = time.time()
            yesterday = now - 28 * 3600.0
            old_week = now - 6 * 86400.0

            record_recall_event(
                "browser",
                "brave.exe",
                "OZON — главная",
                url="https://ozon.ru/search/?text=куртка",
                snippet="Поиск товаров на Озон",
                ts=yesterday - 300,
                db_path=db,
            )
            record_recall_event(
                "browser",
                "brave.exe",
                "Куртка демисезонная чёрная — OZON",
                url="https://ozon.ru/product/kurtka-black-111",
                snippet="Чёрная стеганая куртка 5200 руб",
                ts=yesterday - 120,
                db_path=db,
            )
            record_recall_event(
                "browser",
                "brave.exe",
                "Кожанка мужская осень — OZON",
                url="https://ozon.ru/product/kurtka-brown-999",
                snippet="Коричневая кожаная куртка, натуральная кожа, 8490 ₽",
                ts=yesterday,
                db_path=db,
            )
            record_recall_event(
                "browser",
                "brave.exe",
                "Старая коричневая куртка — OZON",
                url="https://ozon.ru/product/kurtka-old-000",
                snippet="Коричневая куртка неделю назад",
                ts=old_week,
                db_path=db,
            )

            res = search_recall("помнишь куртку коричневую смотрел вчера на озоне", db_path=db)
            self.assertEqual(res["status"], "ok")
            self.assertGreaterEqual(res["count"], 2)
            self.assertTrue(res["has_more"])
            # Product matching BOTH brown + ozon + jacket yesterday must rank #1, and 6-day-old must be excluded by "вчера"
            self.assertEqual(res["matches"][0]["url"], "https://ozon.ru/product/kurtka-brown-999")
            self.assertFalse(any("kurtka-old-000" in m["url"] for m in res["matches"]))

            nxt = next_recall_candidate()
            self.assertEqual(nxt["status"], "ok")
            self.assertEqual(nxt["position"], 2)
            self.assertNotEqual(nxt["candidate"]["url"], "https://ozon.ru/product/kurtka-brown-999")
        finally:
            td.cleanup()

    def test_prune_ttl_facade_agent_routing_and_panel_api(self) -> None:
        import friday.config as cfg_mod
        import friday.core.recall as recall_mod
        from friday.core.agent import FridayAgent
        from friday.core.tools_facade import memory as memory_facade
        from friday.ui.web_panel import WebControlPanel

        td, db = self._tmp_db()
        try:
            now = time.time()
            recall_mod.record_recall_event(
                "browser",
                "brave.exe",
                "Кроссовки беговые Nike — OZON",
                url="https://ozon.ru/product/nike-55",
                snippet="Белые беговые кроссовки",
                ts=now - 2 * 86400.0,
                db_path=db,
            )
            recall_mod.record_recall_event(
                "browser",
                "brave.exe",
                "Очень старый товар",
                url="https://ozon.ru/product/ancient-1",
                snippet="Устаревшая запись",
                ts=now - 45 * 86400.0,
                db_path=db,
            )
            removed = recall_mod.prune_recall(retention_days=14, db_path=db)
            self.assertEqual(removed, 1)

            # Recall queries and follow-ups must never be intercepted by 0-tool direct chat
            self.assertFalse(FridayAgent._is_pure_knowledge_or_chat_query("пятница помнишь куртку на озоне вчера?"))
            self.assertFalse(FridayAgent._is_pure_knowledge_or_chat_query("не, это не та, другую"))

            with patch.object(recall_mod, "RECALL_DB_PATH", db):
                f_res = memory_facade(action="recall_search", query="кроссовки на озоне")
                self.assertEqual(f_res["status"], "ok")
                self.assertEqual(f_res["matches"][0]["url"], "https://ozon.ru/product/nike-55")

                panel = WebControlPanel(port=0)
                panel.start()
                port = panel._server.server_address[1]
                base = f"http://127.0.0.1:{port}"
                try:
                    with urllib.request.urlopen(f"{base}/api/recall/stats", timeout=5) as r:
                        st = json.loads(r.read().decode("utf-8"))
                        self.assertTrue(st["ok"])
                        self.assertEqual(st["stats"]["count"], 1)

                    with urllib.request.urlopen(f"{base}/api/recall/search?q=nike", timeout=5) as r:
                        sr = json.loads(r.read().decode("utf-8"))
                        self.assertTrue(sr["ok"])
                        self.assertEqual(sr["count"], 1)

                    req_clr = urllib.request.Request(
                        f"{base}/api/recall/clear",
                        data=b"{}",
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_clr, timeout=5) as r:
                        cl = json.loads(r.read().decode("utf-8"))
                        self.assertTrue(cl["ok"])
                        self.assertEqual(cl["deleted"], 1)
                finally:
                    panel.stop()
        finally:
            td.cleanup()

        # Verify config savers without touching real .env
        mem_env: dict[str, str] = {}
        saved_env = {k: os.environ.get(k) for k in ("FRIDAY_RECALL_ENABLED", "FRIDAY_RECALL_DAYS", "FRIDAY_RECALL_PAUSE_GAMES")}

        def _fake_upsert(k: str, v: str) -> None:
            mem_env[k] = v
            os.environ[k] = v

        try:
            with (
                patch.object(cfg_mod, "load_config", return_value=None),
                patch.object(cfg_mod, "_upsert_env_var", side_effect=_fake_upsert),
            ):
                self.assertFalse(cfg_mod.save_recall_enabled(False))
                self.assertEqual(cfg_mod.save_recall_retention_days(200), 90)
                self.assertTrue(cfg_mod.save_recall_pause_in_games(True))
                self.assertEqual(mem_env["FRIDAY_RECALL_ENABLED"], "0")
                self.assertEqual(mem_env["FRIDAY_RECALL_DAYS"], "90")
        finally:
            for k, old_v in saved_env.items():
                if old_v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old_v

        # Hybrid Groq router must stay off for Recall ("смотрел/открой товар...") & active cursor follow-ups
        from friday.core.groq_client import _COMPACT_TOOL_DOCS
        import friday.core.groq_runner as gr_mod

        agent = FridayAgent(api_key="", persist_history=False)
        with (
            patch.object(gr_mod, "get_groq_api_key", return_value="gsk_test"),
            patch.object(gr_mod, "get_llm_provider", return_value="hybrid"),
        ):
            self.assertFalse(agent._should_use_groq("открой постельное белье которое я смотрел"))
            self.assertFalse(agent._should_use_groq("помнишь вчера на озоне смотрел куртку"))
            with patch.object(gr_mod, "has_active_recall_cursor", return_value=True):
                self.assertFalse(agent._should_use_groq("не то, открой другое"))

        self.assertIn("recall_search", _COMPACT_TOOL_DOCS["memory"])
        self.assertIn("recall_next", _COMPACT_TOOL_DOCS["memory"])
        self.assertIn("recall_recent", _COMPACT_TOOL_DOCS["memory"])
