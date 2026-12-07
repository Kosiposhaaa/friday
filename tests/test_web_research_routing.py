"""Tests for universal site-agnostic web research prompt, smart-tier routing, and Groq gating."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from friday.core import groq_runner
from friday.core.agent import FridayAgent
from friday.core.agent_llm import is_pure_knowledge_or_chat_query, select_route_tier
from friday.core.web_booking_prompt import WEB_AGENT_PROTOCOL, WEB_AGENT_PROTOCOL_EN


class TestWebResearchRouting(unittest.TestCase):
    def test_select_route_tier_escalates_conversational_shopping_and_research(self) -> None:
        smart_queries = (
            "Пятница, найди мне на Озоне креатин с хорошими отзывами от 800 до 1500 рублей",
            "подбери беспроводные наушники до 5000 с нормальным рейтингом",
            "выбери выгодный отель в Сочи",
            "сравни два микрофона по характеристикам и цене",
            "Создай мне HTML-страничку про Пятницу",
        )
        for q in smart_queries:
            self.assertEqual(select_route_tier(q), "smart", f"Expected smart for: {q}")
            self.assertEqual(FridayAgent._select_route_tier(q), "smart")

        for fast_q in ("открой ютуб", "поставь паузу", "включи музыку"):
            self.assertEqual(select_route_tier(fast_q), "fast", f"Expected fast for: {fast_q}")

    def test_hybrid_mode_routes_research_to_gemini_not_groq(self) -> None:
        fake_agent = SimpleNamespace(_discussion_mode=False, _last_tool_domain="")
        with (
            patch.object(groq_runner, "get_groq_api_key", return_value="gsk_test"),
            patch.object(groq_runner, "get_llm_provider", return_value="hybrid"),
            patch.object(groq_runner, "has_active_recall_cursor", return_value=False),
        ):
            self.assertFalse(
                groq_runner.should_use_groq(
                    fake_agent,
                    "найди мне на Озоне креатин с хорошими отзывами и нормальной ценой",
                )
            )
            self.assertFalse(
                groq_runner.should_use_groq(fake_agent, "подбери наушники с высоким рейтингом")
            )
            self.assertFalse(
                groq_runner.should_use_groq(fake_agent, "Создай мне HTML-страничку про Пятницу")
            )
            self.assertTrue(groq_runner.should_use_groq(fake_agent, "открой калькулятор"))
            self.assertTrue(
                groq_runner.should_use_groq(
                    fake_agent, "закрой все вкладки с магазинами кроме озона"
                )
            )

    def test_pure_chat_classifier_never_skips_tools_for_selection(self) -> None:
        self.assertFalse(is_pure_knowledge_or_chat_query("подбери креатин на озоне"))
        self.assertFalse(is_pure_knowledge_or_chat_query("выбери наушники на вб"))

    def test_web_protocol_contains_universal_comparison_and_antibot_rules(self) -> None:
        self.assertIn("3–5 реальных карточек", WEB_AGENT_PROTOCOL)
        self.assertIn("антибот", WEB_AGENT_PROTOCOL)
        self.assertIn("подтверждения не нажимай", WEB_AGENT_PROTOCOL)
        self.assertIn("at least 3–5 real candidates", WEB_AGENT_PROTOCOL_EN)
        self.assertIn("anti-bot", WEB_AGENT_PROTOCOL_EN)
