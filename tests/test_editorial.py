import gc
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup

from astrbot_plugin_newsflow.core.collector.collector import NewsCollector
from astrbot_plugin_newsflow.core.config.config import settings
from astrbot_plugin_newsflow.core.editorial import (
    policy_stage,
    industry_signal,
    unusable_preview,
)
from astrbot_plugin_newsflow.core.filter.evidence import (
    quantities,
    reports_conflict,
    ungrounded_quantity,
)
from astrbot_plugin_newsflow.core.filter.filter import AIFilter, AITranslator
from astrbot_plugin_newsflow.core.newsletter.newsletter import NewsletterGenerator
from astrbot_plugin_newsflow.core.storage.storage import NewsStorage


def article(i, title, **fields):
    return dict(
        {
            "id": i,
            "title": title,
            "summary": "",
            "source": "Bloomberg",
            "topic": "科技产业",
            "link": f"https://example.invalid/{i}",
            "category": "英文",
            "ai_summary": "",
            "published": datetime.now(timezone.utc).isoformat(),
            "event_key": f"event-{i}",
            "story_key": f"story-{i}",
            "relevance_score": 7,
        },
        **fields,
    )


class EditorialTests(unittest.TestCase):
    def setUp(self):
        self.f = object.__new__(AIFilter)
        self.f.storage = SimpleNamespace(get_recent_events=lambda **kwargs: {})
        self.f.source_priorities = {}

    def test_policy_is_specific_to_publisher_actor_and_action(self):
        for title in (
            "China Weighs New Tax Incentives for Chipmakers",
            "China May Relax Restrictions on Home Purchases",
            "Beijing Plans to Extend EV Subsidies",
            "China’s Central Bank Is Considering New Rules for Lenders",
            "PBOC to cut reserve requirements",
            "中国政府拟调整新能源汽车补贴政策",
        ):
            for source in ("Bloomberg", "The Wall Street Journal"):
                self.assertEqual(
                    policy_stage(article(1, title, source=source)), "政策动向", title
                )
            self.assertFalse(
                policy_stage(article(1, title, source="Reuters（Bluesky 发帖）"))
            )
        self.assertEqual(
            policy_stage(article(1, "China Unveils Tax Rules for Lenders")), "中国政策"
        )
        for title in (
            "EU imposes tariffs on China",
            "US Orders China to Lift Export Ban",
            "Analysts expect Beijing to cut interest rates",
            "China Fines Platform $50 Million for Violations",
            "China's EV makers plan to expand output",
            "China Logs Longer Work Hours",
        ):
            self.assertFalse(policy_stage(article(1, title)), title)

    def test_policy_wins_one_slot_even_when_model_prefers_duplicate(self):
        policy = article(
            1, "China Weighs New Tax Credits for Chipmakers", relevance_score=5
        )
        wire = article(
            2, policy["title"], source="Reuters（Bluesky 发帖）", relevance_score=10
        )
        market = article(3, "A bank reports record profit", relevance_score=10)
        response = json.dumps(
            {"keep_indices": [1, 2], "duplicates": [{"remove": 0, "keep": 1}]}
        )
        kept = self.f._parse_dedup_response([policy, wire, market], response)
        self.assertEqual(self.f._categorize_by_topic(kept, max_news=1), [policy])
        self.assertEqual(policy["topic"], "政策监管")
        self.assertEqual(policy["also_reported"]["source"], wire["source"])
        self.assertEqual(
            self.f._keyword_filter([policy], {"include": [], "exclude": []}), [policy]
        )

    def test_industry_event_wins_tie_and_routine_fine_does_not_get_policy_label(self):
        orders = article(1, "Chipmaker wins new orders worth $1 billion")
        generic = article(2, "Company gives a speech on market conditions")
        self.assertTrue(industry_signal(orders))
        self.assertEqual(
            self.f._categorize_by_topic([generic, orders], max_news=1), [orders]
        )
        pending = article(
            3, "China is considering new chip subsidies", relevance_score=5
        )
        pending.update(
            title_original=pending["title"],
            title="中国拟补贴芯片企业",
            ai_summary="中国正考虑向芯片企业发放生产补贴。",
        )
        older = article(
            4,
            "China plans new lending rules",
            _supplemented_48h=True,
            relevance_score=10,
        )
        html = object.__new__(NewsletterGenerator)._generate_html(
            "日报", "2026-12-17", {"英文": [generic, older, orders, pending]}, 4
        )
        cards = BeautifulSoup(html, "html.parser").select(".brief-card")
        self.assertEqual(
            [c.select_one(".brief-summary")["href"] for c in cards],
            [pending["link"], orders["link"], generic["link"], older["link"]],
        )
        self.assertIn("政策动向", cards[0].get_text())

    def test_skip_wsj_digests_and_reject_historical_wall_entries(self):
        examples = [
            "Plus, unrelated companies are reporting today.",
            "Find insight on autos in the latest Market Talks.",
        ]
        for s in examples:
            row = article(
                1,
                "Google reaches a settlement",
                source="The Wall Street Journal",
                summary=s,
            )
            self.assertEqual(self.f._coarse_filter([row], {}), [])
            self.assertTrue(row["_hard_excluded"])
        self.assertFalse(
            unusable_preview(
                "BBC News", "Business news", "The Plus, Inc. board approved the deal."
            )
        )
        args = article(
            2,
            "Ordinary headline",
            source="Financial Times",
            summary="Sign in to continue",
        )
        self.assertEqual(self.f._coarse_filter([args], {}), [])

    def test_web_challenge_cannot_replace_real_rss_description(self):
        c = NewsCollector()
        source = next(x for x in c.news_sources if x["name"] == "BBC News")
        payload = f"<rss version='2.0'><channel><title>Test</title><item><title>Port reopens</title><pubDate>{format_datetime(datetime.now(timezone.utc))}</pubDate><link>https://example.invalid/port</link><description>Operations resumed this morning.</description></item></channel></rss>"
        with (
            patch.object(
                c,
                "_request",
                return_value=SimpleNamespace(status_code=200, content=payload.encode()),
            ),
            patch.object(
                c,
                "_fetch_full_content",
                return_value=("Security", "Please enable JavaScript to continue"),
            ),
        ):
            result = c._collect_by_rss(source)
        self.assertEqual(result[0]["summary"], "Operations resumed this morning.")

    def test_policy_below_first_page_extra_channel_isolation_and_dedup(self):
        c = NewsCollector()
        src = next(x for x in c.news_sources if x["name"] == "Bloomberg")
        src.update(max_articles=2)
        now = datetime.now(timezone.utc)

        def response(url, source, timeout):
            if "politics" in url:
                return SimpleNamespace(status_code=503)
            name = next(
                (n for n, u in src["extra_channels"].items() if u == url),
                "Bloomberg Markets",
            )
            titles = [
                "Factory expands production capacity",
                "Weekly news",
                "One more event",
            ]
            if "economics" in url:
                titles.append("China weighs new chip subsidies")
            items = "".join(
                f"<item><title>{t}</title><link>https://www.bloomberg.com/news/articles/{now.date()}/story-{i}</link><pubDate>{format_datetime(now - timedelta(hours=i))}</pubDate></item>"
                for i, t in enumerate(titles)
            )
            return SimpleNamespace(
                status_code=200,
                content=f"<rss><channel><title>{name}</title>{items}</channel></rss>".encode(),
            )

        with (
            patch.object(c, "_request", side_effect=response),
            self.assertLogs(level="WARNING"),
        ):
            rows = c._collect_by_rss(src)
        self.assertEqual(len(rows), 2)
        self.assertTrue(policy_stage(rows[0]))
        self.assertEqual(len({r["link"] for r in rows}), 2)

    def test_same_link_and_different_campaign_count_once_before_assessment(self):
        a = article(
            1, "Factory expands capacity", link="https://www.wsj.com/business/a?mod=x"
        )
        b = article(
            2,
            "Factory expands capacity after order",
            link="https://wsj.com/business/a?utm_source=x",
            summary="Volume rose 12%.",
        )
        self.assertEqual(self.f._coarse_filter([a, b], {}), [b])

    def test_distinct_companies_quarters_and_decisions_survive_all_paths(self):
        for a, b in [
            ("甲公司：全年营业收入同比增长18%", "乙公司：全年营业收入同比增长18%"),
            (
                "Delta reports Q2 earnings growth of 20%",
                "Delta reports Q3 earnings growth of 20%",
            ),
            (
                "Delta reports Q2 earnings growth of 20%",
                "Delta reports Q2 earnings growth of 30%",
            ),
            ("委员会批准了某集团的跨国收购计划", "委员会否决了某集团的跨国收购计划"),
            ("中国政府拟议新的芯片补贴计划", "中国政府正式通过新的芯片补贴计划"),
        ]:
            rows = [article(1, a, event_key="same"), article(2, b, event_key="same")]
            self.assertTrue(reports_conflict(*rows), (a, b))
            self.assertEqual(len(self.f._title_deduplicate(rows)), 2)
            mapped = self.f._parse_dedup_response(
                rows,
                json.dumps(
                    {"keep_indices": [0], "duplicates": [{"keep": 0, "remove": 1}]}
                ),
            )
            self.assertEqual(len(self.f._event_deduplicate(mapped)), 2)
            self.assertNotEqual(rows[0]["event_key"], rows[1]["event_key"])

    def test_matching_penalty_keeps_precise_source_and_credible_reference(self):
        a = article(
            1,
            "EU fines Orion €1.9bn over unsafe design",
            source="Financial Times",
            ai_summary="欧盟因产品设计问题对Orion罚款19亿欧元。",
        )
        b = article(
            2,
            "欧盟对Orion罚款19.1亿欧元",
            source="财联社",
            ai_summary="欧盟对Orion罚款19.1亿欧元，Orion表示将向法院上诉。",
        )
        detail = "Orion表示将向法院上诉"
        raw = json.dumps(
            {
                "keep_indices": [0],
                "duplicates": [{"keep": 0, "remove": 1, "detail": detail}],
            }
        )
        rows = self.f._parse_dedup_response([a, b], raw)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["also_reported"]["detail"], detail)
        self.assertNotIn("19.1", a["ai_summary"])
        self.assertEqual(len(self.f._title_deduplicate([a, b])), 1)
        bad = article(3, "美国证交会对Orion罚款19.1亿欧元", source="第三方")
        self.assertFalse(self.f._has_high_confidence_duplicate(bad, [a]))

    def test_linked_source_keeps_own_identity_and_is_remembered_only_on_publish(self):
        a = article(1, "Primary news", event_key="approved")
        b = article(
            2, "Secondary news", source="财联社", ai_summary="公司已完成首批交付。"
        )
        self.f._add_reference(a, b, "公司编造了一个新数字100万美元")
        self.assertEqual(a["also_reported"]["detail"], "")
        with (
            tempfile.TemporaryDirectory() as td,
            patch.object(settings, "database_path", str(Path(td) / "test.db")),
            patch.object(
                settings,
                "newsletter_settings",
                dict(settings.newsletter_settings, output_dir=td),
            ),
        ):
            st = NewsStorage()
            self.assertFalse(st.get_recent_events())
            path = NewsletterGenerator().generate([a])
            doc = BeautifulSoup(Path(path).read_text(encoding="utf8"), "html.parser")
            self.assertEqual(doc.select_one(".brief-reference a")["href"], b["link"])
            self.assertEqual(len(doc.select(".brief-card")), 1)
            self.f.storage = st
            self.assertEqual(self.f._event_deduplicate([b]), [])
            gc.collect()

    def test_amount_equivalence_and_cross_article_contamination(self):
        self.assertEqual(
            quantities("$14 million and €1.9bn"), quantities("1400万美元和19亿欧元")
        )
        self.assertEqual(quantities("417 million yuan"), quantities("4.17亿元"))
        news = article(1, "Company fined €1.9bn")
        self.assertTrue(ungrounded_quantity(news, "公司被罚19.1亿欧元。"))
        self.assertTrue(ungrounded_quantity(news, "公司被罚19亿美元。"))
        self.assertFalse(ungrounded_quantity(news, "公司被罚19亿欧元。"))
        result = self.f._parse_filter_result(
            [news],
            json.dumps(
                {
                    "results": {
                        "0": {"keep": 1, "score": 8, "summary": "公司被罚19.1亿欧元。"}
                    }
                }
            ),
        )
        self.assertNotIn("19.1", result[0]["ai_summary"])

    def test_policy_uncertainty_not_upgraded_by_translation(self):
        row = article(1, "China considers new subsidies for battery plants")
        bad = "中国已批准电池厂新补贴政策。"
        result = self.f._parse_filter_result(
            [row],
            json.dumps({"results": {"0": {"keep": 1, "score": 6, "summary": bad}}}),
        )
        self.assertNotIn("已批准", result[0]["ai_summary"])
        t = object.__new__(AITranslator)
        t._apply_translation(row, bad, bad)
        self.assertNotIn("已批准", row["ai_summary"])
        self.assertNotIn("已批准", row["title"])

    def test_incomplete_and_reordered_translation_never_moves_to_another_item(self):
        t = object.__new__(AITranslator)
        batch = [article(i, f"Example {i}") for i in range(3)]
        with patch.object(t, "_translate_single_fallback") as fallback:
            t._apply_blocks(
                batch,
                "[2] 第三家公司\n第三家公司开始交付。\n\n[0] 第一家公司\n第一家公司收入增长。",
            )
        fallback.assert_called_once_with(batch[1])
        self.assertEqual(
            [x["title"] for x in batch], ["第一家公司", "Example 1", "第三家公司"]
        )

    def test_converted_cny_does_not_trigger_duplicate_dollar_clause(self):
        news = article(
            1,
            "Company fined $62 million",
            summary="The fine totaled 417 million yuan.",
            ai_summary="市场监管部门因审核违规对企业罚款4.17亿元。",
        )
        title = "企业因审核违规被罚6200万美元"
        t = object.__new__(AITranslator)
        t._apply_translation(news, title, "企业被罚款4.17亿元。")
        self.assertEqual(
            news["ai_summary"], "市场监管部门因审核违规对企业罚款4.17亿元。"
        )

    def test_prefer_grounded_same_event_and_preserve_attributed_reaction(self):
        weaker = article(
            1,
            "Orion reports slower sales growth",
            source="The Wall Street Journal",
            _summary_fallback=True,
            ai_summary="Orion称销售增速放缓，公司股价大幅下跌。",
            event_key="orion-results",
        )
        stronger = article(
            2,
            "Orion reports record profit",
            source="Reuters（Bluesky 发帖）",
            ai_summary="Orion上半年利润增长35%，但销售增速放缓。",
            event_key="orion-results",
        )
        # The model may choose the less informative article.
        rows = self.f._parse_dedup_response(
            [weaker, stronger],
            json.dumps({"keep_indices": [0], "duplicates": [{"remove": 1, "keep": 0}]}),
        )
        self.assertEqual([n["id"] for n in rows], [2])
        self.assertEqual(rows[0]["also_reported"]["detail"], "公司股价大幅下跌")

    def test_rejected_policy_and_archived_advert_do_not_enter_reserve(self):
        row = article(1, "China weighs semiconductor incentives")
        self.assertEqual(
            self.f._parse_filter_result(
                [row], json.dumps({"results": {"0": {"keep": 0, "score": 10}}})
            ),
            [],
        )
        self.assertEqual(self.f._build_ai_reserve([row], []), [])
        archived = article(
            2,
            "行业消息",
            source="The Wall Street Journal",
            summary_original="Plus, an unrelated headline.",
        )
        self.assertEqual(self.f._coarse_filter([archived], {}), [])

    def test_different_fined_companies_are_distinct_even_with_equal_event_keys(self):
        a = article(
            1,
            "EU fines Orion €1.9bn for violations of the digital services act",
            event_key="eu-fine",
        )
        b = article(
            2,
            "EU fines Atlas €1.9bn for violations of the digital services act",
            event_key="eu-fine",
        )
        self.assertFalse(self.f._has_mapped_duplicate_evidence(a, b))
        self.assertEqual(len(self.f._title_deduplicate([a, b])), 2)
        self.assertEqual(len(self.f._refill_after_dedup([a], [b], 20)), 2)
