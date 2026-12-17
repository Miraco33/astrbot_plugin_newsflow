"""Read publisher-supplied previews only. Never request article bodies."""

import logging
import re
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from time import monotonic
from xml.etree import ElementTree

import requests
from bs4 import BeautifulSoup

from ..editorial import excluded_keyword, unusable_preview

logger = logging.getLogger(__name__)

_REUTERS_DID = "did:plc:jbvnehrrdqoulco4rf5gxg5r"
_CHANNELS = {"bloomberg": "Bloomberg Markets", "wsj": "WSJ.com: US Business"}
_ARTICLES = {
    "bloomberg": re.compile(
        r"https://www\.bloomberg\.com/news/articles/\d{4}-\d{2}-\d{2}/[\w-]+"
    ),
    "wsj": re.compile(
        r"https://www\.wsj\.com/(?!opinion/|buyside/|pro/)[\w/-]+-[0-9a-f]{8}"
    ),
    "reuters": re.compile(
        r"https://www\.reuters\.com/(?!sports/|podcasts/|video/)[\w/-]+-(\d{4}-\d{2}-\d{2})/"
    ),
}


def _text(value):
    if not isinstance(value, str):
        return ""
    if "<" in value or "&#" in value or "&nbsp;" in value:
        value = BeautifulSoup(value, "html.parser").get_text(" ", strip=True)
    return " ".join(re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", value).split())


def _rss_items(data, expected_title):
    # Select the actual RSS description, never content:encoded or a GUID fallback.
    channel = ElementTree.fromstring(data).find("channel")
    if channel is None or channel.findtext("title") != expected_title:
        raise ValueError("RSS 频道标识不匹配")
    for item in channel.findall("item"):
        try:
            published = parsedate_to_datetime(item.findtext("pubDate", ""))
        except (ValueError, OverflowError, TypeError):
            continue
        yield (
            published,
            item.findtext("link"),
            item.findtext("title"),
            item.findtext("description"),
        )


def _reuters_items(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("feed"), list):
        raise ValueError("Bluesky 未返回公开帖子列表")
    for row in payload["feed"]:
        if not isinstance(row, dict) or "reason" in row:
            continue
        post = row.get("post")
        if not isinstance(post, dict):
            continue
        author, record = post.get("author"), post.get("record")
        if not isinstance(author, dict) or not isinstance(record, dict):
            continue
        if author.get("did") != _REUTERS_DID or author.get("handle") != "reuters.com":
            continue
        if "reply" in record or record.get("$type") != "app.bsky.feed.post":
            continue
        embed = record.get("embed")
        if (
            not isinstance(embed, dict)
            or embed.get("$type") != "app.bsky.embed.external"
        ):
            continue
        card = embed.get("external")
        if not isinstance(card, dict):
            continue
        try:
            posted = datetime.fromisoformat(
                str(record.get("createdAt", "")).replace("Z", "+00:00")
            )
        except ValueError:
            continue
        yield posted, card.get("uri"), card.get("title"), card.get("description")


def public_entries(response, source, proxies):
    publisher = source["public_feed"]
    items = (
        _reuters_items(response.json())
        if publisher == "reuters"
        else _rss_items(
            response.content, source.get("channel_title") or _CHANNELS[publisher]
        )
    )
    now = datetime.now(timezone.utc)
    recent = [
        item
        for item in items
        if item[0].tzinfo
        and -timedelta(minutes=5) <= now - item[0] <= timedelta(hours=48)
    ]
    limit = max(0, int(source["max_articles"]))
    # Rank the full RSS window before applying the per-publisher cap.
    if publisher != "reuters" and limit:
        limit = len(recent)
    seen = set()
    deadline = monotonic() + 15
    attempts = 0
    with requests.Session() as session:
        for published, link, title, summary in sorted(
            recent, key=lambda item: item[0], reverse=True
        ):
            if len(seen) >= limit:
                break
            title, summary = _text(title), _text(summary)
            if (
                not title
                or not isinstance(link, str)
                or unusable_preview(source["name"], title, summary)
            ):
                continue
            if excluded_keyword(source, title, summary):
                continue

            if publisher == "reuters" and re.fullmatch(
                r"https://reut\.rs/[a-zA-Z0-9]+", link
            ):
                # Only inspect the shortener's Location, never follow it to a page.
                if attempts >= limit or monotonic() >= deadline:
                    logger.info("Reuters 短链核验达到本次上限")
                    break
                attempts += 1
                try:
                    redirect = session.head(
                        link,
                        allow_redirects=False,
                        timeout=4,
                        proxies=proxies,
                        headers={"User-Agent": "NewsFlow/2.0 RSS reader"},
                    )
                except requests.RequestException as exc:
                    logger.warning(
                        "Reuters 短链核验失败，停止本轮核验 (%s)", type(exc).__name__
                    )
                    break
                if (
                    redirect.status_code in (401, 403, 429)
                    or redirect.status_code >= 500
                ):
                    logger.warning(
                        "Reuters 短链核验停止，HTTP %s", redirect.status_code
                    )
                    break
                if not redirect.is_redirect:
                    continue
                link = redirect.headers["Location"]

            link = re.split(r"[?#]", link, 1)[0]
            match = _ARTICLES[publisher].fullmatch(link)
            if not match or link in seen:
                continue
            if publisher == "reuters":
                # A new post can link to an old story. The slug is only a date check.
                try:
                    day = date.fromisoformat(match[1])
                except ValueError:
                    continue
                if not 0 <= (published.astimezone(timezone.utc).date() - day).days <= 1:
                    continue
            seen.add(link)
            yield {
                "title": title,
                "link": link,
                "summary": summary,
                "published": published.isoformat(),
            }
