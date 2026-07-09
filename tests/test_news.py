"""fetch_news tool: feed parsing, formatting, caps, and wiring (offline)."""

import json

from minx.core import toolkit
from minx.settings import Settings
from minx.tools import builtin_tools as bt
from minx.tools import news

RSS_BODY = """<?xml version="1.0"?>
<rss version="2.0"><channel><title>Feed</title>
<item>
  <title>Story One</title>
  <link>https://example.com/1</link>
  <pubDate>Mon, 06 Jul 2026 10:00:00 GMT</pubDate>
  <description>&lt;p&gt;Hello &amp;amp;   goodbye&lt;/p&gt;</description>
</item>
<item>
  <title>Story Two</title>
  <link>https://example.com/2</link>
  <pubDate>Tue, 07 Jul 2026 10:00:00 GMT</pubDate>
  <description>Plain text</description>
</item>
</channel></rss>
"""

ATOM_BODY = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<title>Atom Feed</title>
<entry>
  <title>Atom Story</title>
  <link href="https://example.com/3"/>
  <updated>2026-07-06T00:00:00Z</updated>
  <summary>Atom summary</summary>
</entry>
</feed>
"""


def _story(n: int, domain: str = "example.com") -> dict:
    return {
        "title": f"Story {n}",
        "link": f"https://{domain}/{n}",
        "published": "2026-07-06",
        "summary": f"Summary {n}",
        "source_domain": domain,
    }


def test_clean_html_strips_tags_entities_whitespace():
    assert news._clean_html("<p>Hello &amp;   <b>bold</b>\nworld</p>") == "Hello & bold world"
    assert news._clean_html("") == ""
    assert news._clean_html("   ") == ""


def test_feed_domain_www_and_subdomain_collapse():
    assert news._feed_domain("https://www.wired.com/feed/rss") == "wired.com"
    assert news._feed_domain("https://feeds.arstechnica.com/arstechnica/index") == "arstechnica.com"
    assert news._feed_domain("https://aeon.co/feed") == "aeon.co"


def test_feed_domain_feedburner_uses_path_slug():
    assert news._feed_domain("https://feeds.feedburner.com/RockPaperShotgun") == "RockPaperShotgun"


def test_fetch_feed_parses_rss(monkeypatch):
    monkeypatch.setattr(news, "_http_get", lambda url: RSS_BODY)
    stories = news._fetch_feed("https://www.example.com/feed")
    assert len(stories) == 2
    first = stories[0]
    assert first["title"] == "Story One"
    assert first["link"] == "https://example.com/1"
    assert first["published"].startswith("Mon, 06 Jul 2026")
    assert first["summary"] == "Hello & goodbye"  # tags stripped, entity unescaped
    assert first["source_domain"] == "example.com"


def test_fetch_feed_atom_falls_back_to_updated(monkeypatch):
    monkeypatch.setattr(news, "_http_get", lambda url: ATOM_BODY)
    stories = news._fetch_feed("https://atom.example.org/feed")
    assert len(stories) == 1
    assert stories[0]["published"] == "2026-07-06T00:00:00Z"
    assert stories[0]["summary"] == "Atom summary"


def test_fetch_all_counts_only_answered_feeds(monkeypatch):
    def fake_fetch(url):
        if "dead" in url:
            raise OSError("connection refused")
        return [_story(1)]

    monkeypatch.setattr(news, "_fetch_feed", fake_fetch)
    stories, answered = news._fetch_all(["https://ok.example/f", "https://dead.example/f"])
    assert len(stories) == 1
    assert answered == 1


def test_fetch_news_formats_header_and_blocks(monkeypatch):
    stories = [_story(1, "alpha.com"), _story(2, "beta.org")]
    monkeypatch.setattr(news, "_fetch_all", lambda feeds: (stories, len(feeds)))
    out = news.fetch_news(["news"], None)
    total = len(news.CATEGORY_FEEDS["news"])
    assert out.startswith(f"Sources ({total}/{total} feeds, 2 stories): alpha.com, beta.org")
    assert "Title: Story 1\nSource: alpha.com\nLink: https://alpha.com/1" in out
    assert "Published: 2026-07-06\nSummary: Summary 2" in out


def test_fetch_news_null_is_unlimited_cap_is_model_choice(monkeypatch):
    stories = [_story(n) for n in range(150)]
    monkeypatch.setattr(news, "_fetch_all", lambda feeds: (stories, len(feeds)))
    capped = news.fetch_news(["news"], 3)
    assert "3 of 150 stories" in capped
    assert capped.count("Title: ") == 3
    unlimited = news.fetch_news(["news"], None)
    assert "150 stories" in unlimited and "of 150" not in unlimited
    assert unlimited.count("Title: ") == 150
    oversized = news.fetch_news(["news"], 500)  # cap past the end keeps everything
    assert "150 stories" in oversized and "of 150" not in oversized


def test_fetch_news_merges_and_dedupes_categories(monkeypatch):
    seen: list[list[str]] = []

    def fake_fetch_all(feeds):
        seen.append(list(feeds))
        return [_story(1)], len(feeds)

    monkeypatch.setattr(news, "_fetch_all", fake_fetch_all)
    news.fetch_news(["finance", "news", "news"], None)
    expected = list(news.CATEGORY_FEEDS["news"]) + list(news.CATEGORY_FEEDS["finance"])
    assert seen == [expected]  # duplicates collapsed, dict order kept


def test_fetch_news_error_paths(monkeypatch):
    assert news.fetch_news([], None).startswith("error: no categories")
    assert news.fetch_news(["sports"], None).startswith("error: unknown categories: sports")
    assert news.fetch_news(["news"], 0).startswith("error: max_stories must be")
    assert news.fetch_news(["news"], -5).startswith("error: max_stories must be")
    monkeypatch.setattr(news, "_fetch_all", lambda feeds: ([], 0))
    out = news.fetch_news(["games"], None)
    total = len(news.CATEGORY_FEEDS["games"])
    assert out == f"error: no stories retrieved (0/{total} feeds answered)"


def test_call_function_routes_fetch_news(monkeypatch):
    monkeypatch.setattr(news, "_fetch_all", lambda feeds: ([_story(1)], len(feeds)))
    out = bt.call_function(
        "fetch_news", json.dumps({"categories": ["news"], "max_stories": None})
    )
    assert out.startswith("Sources (")
    assert "Title: Story 1" in out


def test_news_definition_is_strict():
    params = bt.NEWS_TOOL_DEFINITION["parameters"]
    assert params["additionalProperties"] is False
    assert sorted(params["required"]) == sorted(params["properties"])
    assert params["properties"]["categories"]["items"]["enum"] == ["news", "games", "finance"]


def test_toolkit_gates_news_tool():
    on = Settings()
    assert bt.NEWS_TOOL_DEFINITION in toolkit.build_tools(on)
    off = Settings()
    off.enabled_tools.discard("news")
    assert bt.NEWS_TOOL_DEFINITION not in toolkit.build_tools(off)
