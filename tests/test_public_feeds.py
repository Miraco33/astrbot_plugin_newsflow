import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import patch

from astrbot_plugin_newsflow.core.collector.collector import NewsCollector
from astrbot_plugin_newsflow.core.config.config import settings


NOW = datetime.now(timezone.utc).replace(microsecond=0)
WSJ = "https://www.wsj.com/business/deal-1234abcd"
BLOOMBERG = "https://www.bloomberg.com/news/articles/2026-02-01/market-report"
REUTERS = f"https://www.reuters.com/business/market-deal-{NOW.date()}/"


def rss(*items, name="WSJ.com: US Business"):
    return SimpleNamespace(
        status_code=200,
        content=f"<rss><channel><title>{name}</title>{''.join(items)}</channel></rss>".encode(),
    )


def item(url, title="Merger signed", description="Two firms signed a deal.", when=NOW):
    return (
        f"<item><title>{title}</title><link>{url}</link>"
        f"<pubDate>{format_datetime(when)}</pubDate>"
        f"<description><![CDATA[{description}]]></description>"
        "<content:encoded xmlns:content='urn:test'>Ignore this body</content:encoded></item>"
    )


def post(link=REUTERS, **fields):
    return {
        "post": {
            "author": {
                "handle": "reuters.com",
                "did": "did:plc:jbvnehrrdqoulco4rf5gxg5r",
            },
            "record": {
                "$type": "app.bsky.feed.post",
                "createdAt": NOW.isoformat(),
                "text": "Do not copy the post or its hashtags",
                "embed": {
                    "$type": "app.bsky.embed.external",
                    "external": {
                        "uri": link,
                        "title": "Merger signed",
                        "description": "Two firms signed a \u200bdeal.",
                    },
                },
                **fields,
            },
        },
    }


def bluesky(*rows):
    return SimpleNamespace(status_code=200, json=lambda: {"feed": list(rows)})


class PublicFeedTests(unittest.TestCase):
    def setUp(self):
        self.collector = NewsCollector()
        self.feeds = {
            s["public_feed"]: s
            for s in settings.resolved_news_sources()
            if s.get("public_feed")
        }

    def collect(self, key, response, **options):
        self.collector.news_sources = [
            {**self.feeds[key], "extra_channels": {}, **options}
        ]
        with (
            patch.object(self.collector, "_request", return_value=response) as request,
            patch.object(self.collector, "_fetch_full_content") as fetch,
        ):
            news = self.collector.collect_news()
        fetch.assert_not_called()
        request.assert_called_once()
        return news

    def test_no_page_fetch_even_for_empty_rss_description(self):
        rows = self.collect(
            "bloomberg",
            rss(
                item(BLOOMBERG, description=""),
                item(BLOOMBERG.replace("articles", "videos")),
                item(BLOOMBERG.replace(".com", ".com.example.org")),
                name="Bloomberg Markets",
            ),
        )
        self.assertEqual(
            [(x["source"], x["summary"]) for x in rows], [("Bloomberg", "")]
        )

    def test_wsj_sorts_deduplicates_and_limits_after_validation(self):
        rows = self.collect(
            "wsj",
            rss(
                item(WSJ.replace("deal", "older"), when=NOW - timedelta(hours=2)),
                item(WSJ + "?mod=rss", description="<p>Official preview</p>"),
                item(WSJ + "?mod=other", title="Updated headline"),
                item(WSJ.replace("deal", "next")),
            ),
            max_articles=2,
        )
        self.assertEqual([x["link"] for x in rows], [WSJ, WSJ.replace("deal", "next")])
        self.assertEqual(rows[0]["summary"], "Official preview")
        self.assertEqual(rows[0]["published"], NOW.isoformat())

    def test_rejects_old_future_wrong_site_and_wall_content(self):
        rows = self.collect(
            "wsj",
            rss(
                item(WSJ, when=NOW - timedelta(days=3)),
                item(WSJ, when=NOW + timedelta(hours=1)),
                item(WSJ.replace("www.wsj.com", "www.wsj.com@other.test")),
                item(WSJ, title="Access Denied"),
                item(WSJ, description="Please <b>enable JavaScript</b> and cookies"),
                item(WSJ, description="Sign in to continue reading"),
                item(WSJ, description="Subscribe to read the full article"),
                item(WSJ, description="Are you a robot?"),
                item(WSJ, description="请先登录"),
            ),
        )
        self.assertEqual(rows, [])

    def test_membership_prompts_and_article_limits_are_not_news(self):
        for prompt in (
            "You have reached your monthly reading limit.",
            "This story is for members. Log into your account to keep reading.",
            "Start your free trial for unlimited access.",
            "Sign in",
        ):
            with self.subTest(prompt=prompt):
                rows = self.collect("wsj", rss(item(WSJ, description=prompt)))
                self.assertEqual(rows, [])

    def test_reuters_transport_is_not_sport(self):
        for title, count in (
            ("Transport agency approves freight deal", 1),
            ("Sports league approves deal", 0),
        ):
            row = post()
            row["post"]["record"]["embed"]["external"]["title"] = title
            self.assertEqual(len(self.collect("reuters", bluesky(row))), count)

    def test_only_original_reuters_posts_and_verified_article_links(self):
        impostor = post()
        impostor["post"]["author"]["did"] = "did:plc:other"
        renamed = post()
        renamed["post"]["author"]["handle"] = "example.com"
        old = (NOW - timedelta(days=5)).date()
        rows = self.collect(
            "reuters",
            bluesky(
                impostor,
                renamed,
                dict(post(), reason={"$type": "app.bsky.feed.defs#reasonRepost"}),
                post(reply={}),
                post(createdAt="not a date"),
                post(createdAt=NOW.date().isoformat()),
                post(embed={}),
                post(REUTERS.replace(str(NOW.date()), str(old))),
                post(REUTERS.replace("reuters.com", "other.test")),
                post("https://reut.rs.example.org/foo"),
            ),
        )
        self.assertEqual(rows, [])

    def test_reuters_resolves_only_one_hop_and_keeps_post_time(self):
        short = "https://reut.rs/abc123"
        redirects = [
            SimpleNamespace(
                status_code=301, is_redirect=True, headers={"Location": url}
            )
            for url in ("https://example.org/", REUTERS + "?utm_medium=social")
        ]
        with patch("requests.Session.head", side_effect=redirects) as head:
            rows = self.collect(
                "reuters", bluesky(post(short), post(short + "2"), post())
            )
        self.assertEqual(head.call_count, 2)
        for call in head.call_args_list:
            self.assertFalse(call.kwargs["allow_redirects"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["link"], REUTERS)
        self.assertEqual(rows[0]["published"], NOW.isoformat())
        self.assertFalse(rows[0]["_publication_verified"])
        self.assertIn("Bluesky", rows[0]["source"])
        self.assertEqual(rows[0]["summary"], "Two firms signed a deal.")

    def test_reuters_stops_at_rate_limit_and_keeps_valid_rows(self):
        with patch(
            "requests.Session.head", return_value=SimpleNamespace(status_code=429)
        ) as head:
            rows = self.collect(
                "reuters",
                bluesky(
                    post(), post("https://reut.rs/one"), post("https://reut.rs/two")
                ),
            )
        head.assert_called_once()
        self.assertEqual([x["link"] for x in rows], [REUTERS])

    def test_cross_publisher_mapping_merges_only_the_supported_pair(self):
        from astrbot_plugin_newsflow.core.filter.filter import AIFilter

        original = post()
        card = original["post"]["record"]["embed"]["external"]
        card.update(
            title="Orion and partners approve $12 billion for Delta gas plant",
            description="Orion and its partners approved a $12 billion investment in the Delta gas plant.",
        )
        first = self.collect("reuters", bluesky(original))
        others = self.collect(
            "wsj",
            rss(
                item(
                    WSJ,
                    "Orion agrees to $12 billion Delta gas project",
                    "Partners led by Orion approved a $12 billion investment in the Delta gas plant.",
                ),
                item(
                    WSJ.replace("deal", "factory"),
                    "Nova agrees to a $12 billion chip factory",
                    "Nova will build a processor plant at its new manufacturing site.",
                ),
            ),
        )
        ai = object.__new__(AIFilter)
        ai.source_priorities = {}
        selected = ai._parse_dedup_response(
            first + others,
            '{"keep_indices":[0],"duplicates":[{"remove":1,"keep":0},{"remove":2,"keep":0}]}',
        )
        self.assertEqual(
            {x["link"] for x in selected}, {REUTERS, WSJ.replace("deal", "factory")}
        )

    def test_bad_channel_and_html_challenge_do_not_block_other_sources(self):
        self.collector.news_sources = list(self.feeds.values())
        responses = {
            "reuters": SimpleNamespace(status_code=403),
            "bloomberg": rss(item(BLOOMBERG), name="Other feed"),
            "wsj": rss(item(WSJ)),
        }
        with (
            patch.object(
                self.collector,
                "_request",
                side_effect=lambda url, s, timeout: responses[s["public_feed"]],
            ),
            self.assertLogs(level="ERROR") as logs,
        ):
            rows = self.collector.collect_news()
        self.assertEqual(len(logs.records), 2)
        self.assertEqual([x["link"] for x in rows], [WSJ])
        with self.assertLogs(level="ERROR"):
            self.assertEqual(
                self.collect(
                    "wsj",
                    SimpleNamespace(
                        status_code=200, content=b"<html>Access denied</html>"
                    ),
                ),
                [],
            )
