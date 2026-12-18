import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from bs4 import BeautifulSoup

from astrbot_plugin_newsflow.core.config.config import settings
from astrbot_plugin_newsflow.core.filter.evidence import quantities, ungrounded_quantity
from astrbot_plugin_newsflow.core.filter.filter import AIFilter, AITranslator
from astrbot_plugin_newsflow.core.newsletter.newsletter import NewsletterGenerator


class RateTranslationTests(unittest.TestCase):
    def setUp(self):
        self.item = {
            "title": "ECB raises interest rates a quarter point to 2.75%",
            "summary": "The central bank revised its inflation forecast upward.",
            "source": "Financial Times",
            "category": "英文",
            "link": "https://example.invalid/interest-rates",
        }
        self.title = "欧洲央行决定加息25个基点，存款利率将升至2.75%"
        self.summary = "欧洲央行决定加息25个基点，存款利率将升至2.75%，并上调通胀预期。"
        self.translator = object.__new__(AITranslator)
        self.translator.client = Mock()
        self.translator.client.is_configured.return_value = True
        self.enterContext(patch.object(settings, "ai_translate_enabled", True))

    def test_displayed_card_survives_filter_and_batch_translation(self):
        response = {"results": {"0": {"keep": 1, "score": 9, "summary": self.summary}}}
        selected = object.__new__(AIFilter)._parse_filter_result(
            [self.item], json.dumps(response)
        )
        self.assertNotIn("_summary_fallback", self.item)
        self.translator.client.chat.return_value = f"[0] {self.title}\n{self.summary}"
        news = self.translator.translate_news(selected)
        self.translator.client.chat.assert_called_once()
        self.assertEqual(news[0]["translated"], 1)
        self.assertEqual(news[0]["title"], self.title)
        self.assertIn("quarter point", news[0]["title_original"])
        html = object.__new__(NewsletterGenerator)._generate_html(
            "简报", "2026-12-18", {"英文": news}, 1
        )
        card = BeautifulSoup(html, "html.parser").select_one(".brief-summary")
        self.assertEqual(card.text, self.summary)
        self.assertEqual(card["href"], self.item["link"])

    def test_equivalent_rate_units_and_wording(self):
        for source, bps in [
            ("ECB raises rates a quarter point", 25),
            ("A quarter-point rate hike", 25),
            ("A quarter of a percentage point", 25),
            ("Half a percentage point", 50),
            ("Fed cuts rates by half a point", 50),
            ("BOE announces a three-quarter-point rise", 75),
            ("Rates rise three quarters of a percentage point", 75),
            ("0.25 percentage points", 25),
            ("0.25个百分点", 25),
            ("25 basis points", 25),
            ("25bps", 25),
        ]:
            with self.subTest(source=source):
                self.assertEqual(quantities(source), quantities(f"{bps}个基点"))
        self.assertEqual(quantities("2.75 per cent"), quantities("2.75%"))

    def test_still_rejects_inventions_and_percent_confusion(self):
        for bad in (
            "欧洲央行加息50个基点至2.75%。",
            "欧洲央行加息0.25%至2.75%。",
            "欧洲央行加息25个基点至3.75%。",
            "欧洲央行加息275个基点。",
        ):
            self.assertTrue(ungrounded_quantity(self.item, bad))
        self.assertFalse(quantities("Shares rose a quarter point."))
        self.assertFalse(quantities("The Fed published third-quarter earnings."))
        self.assertTrue(
            ungrounded_quantity({"title": "Prices rose 0.25%"}, "上涨25个基点")
        )

    def test_bad_summary_uses_valid_chinese_title(self):
        self.item.update(ai_summary=self.item["title"], _summary_fallback=True)
        self.translator.client.chat.return_value = (
            f"[0] {self.title}\n央行加息50个基点。"
        )
        rows = self.translator.translate_news([self.item])
        self.assertEqual(rows[0]["ai_summary"], self.title)
        self.assertIn(
            self.item["summary"],
            self.translator.client.chat.call_args.kwargs["user_prompt"],
        )

    def test_valid_summary_survives_a_bad_title(self):
        self.item["ai_summary"] = self.summary
        self.translator.client.chat.return_value = (
            "[0] 央行加息50个基点\n央行加息50个基点"
        )
        rows = self.translator.translate_news([self.item])
        self.assertEqual(rows[0]["ai_summary"], self.summary)
        self.assertFalse(rows[0]["translated"])
        self.translator.client.chat.assert_called_once()

    def test_invalid_batch_is_retried_once_in_async_mode(self):
        bad = "[0] 央行加息50个基点\n加息50个基点，利率升至3.75%。"
        self.translator.client.chat_async = AsyncMock(return_value=bad)
        self.translator.client.chat.return_value = f"{self.title}\n{self.summary}"
        rows = asyncio.run(self.translator.translate_news_async([self.item]))
        self.translator.client.chat.assert_called_once()
        self.assertEqual(rows[0]["summary"], self.summary)

    def test_no_english_if_batch_and_retry_both_fail(self):
        other = {"title": "银行上调利率", "category": "中文"}
        self.translator.client.chat.side_effect = [None, "Rate decision\nRates rise."]
        rows = self.translator.translate_news([self.item, other])
        self.assertEqual(rows, [other])
        self.assertEqual(self.translator.client.chat.call_count, 2)
        self.assertFalse(self.item["translated"])

    def test_already_translated_title_and_disabled_translation(self):
        self.item.update(
            title_original=self.item["title"], title=self.title, translated=1
        )
        rows = self.translator.translate_news([self.item])
        self.assertEqual(rows[0]["ai_summary"], self.title)
        with patch.object(settings, "ai_translate_enabled", False):
            original = [{"title": "Rates rise", "category": "英文"}]
            self.assertEqual(self.translator.translate_news(original), original)
        self.translator.client.chat.assert_not_called()
