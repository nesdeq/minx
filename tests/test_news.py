"""fetch_news tool: feed parsing, formatting, and wiring (offline)."""

import json
from types import SimpleNamespace

import pytest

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


def test_clean_html_unescapes_before_stripping():
    # a double-encoded feed arrives with its markup entity-encoded; stripping first would unescape a live tag into the context
    cleaned = news._clean_html("Tip: &lt;script&gt;alert(1)&lt;/script&gt; is bad")
    assert cleaned == "Tip: alert(1) is bad"  # tag neutralized, its text kept
    assert "<script>" not in cleaned


def test_a_less_than_sign_in_the_text_is_not_a_tag():
    for given, text in (
        ("<p>Shares &lt; $5 were hit</p><p>Next</p>", "Shares < $5 were hit Next"),
        ("<p>Growth &lt;2% this year, inflation down</p><p>More</p>", "Growth <2% this year, inflation down More"),
        ("<p>if a &lt; b and c &gt; d</p>", "if a < b and c > d"),
        ("one<!-- note --><br/>two<?php x ?></P >three", "one two three"),
    ):
        assert news._clean_html(given) == text


def test_feed_domain_drops_credentials_and_folds_case():
    assert news._feed_domain("https://user:pass@example.com/feed") == "example.com"
    assert news._feed_domain("https://WWW.Wired.COM/feed/rss") == "wired.com"


def test_public_host_rejects_private_and_non_http_targets():
    # an allowlisted host can redirect, so every hop is re-checked: only an address that is global passes
    for url in (
        "http://127.0.0.1/feed", "http://169.254.169.254/latest/meta-data/", "http://[::1]/feed",
        "http://10.0.0.1/", "http://172.16.0.1/", "http://192.168.1.1/", "http://100.64.0.1/",
        "http://[fc00::1]/", "http://[fe80::1]/", "file:///etc/passwd", "https://",
    ):
        assert not news._public_host(url), url


def test_public_host_wants_every_address_public_an_answer_and_http(monkeypatch):
    _fake_dns(monkeypatch, {
        "mixed.example": ["93.184.216.34", "10.0.0.1"],  # one private address is enough to refuse
        "empty.example": [],
        "public.example": ["93.184.216.34"],
    })
    assert not news._public_host("https://mixed.example/f")
    assert not news._public_host("https://empty.example/f")
    assert not news._public_host("https://unresolvable.example/f")  # a lookup that fails is no answer
    assert not news._public_host("ftp://public.example/f")
    assert news._public_host("https://public.example/f")


def test_fetch_workers_are_daemon_threads(monkeypatch):
    # a ThreadPoolExecutor joins every worker at interpreter exit, so one stuck feed would hold the process open
    import threading

    seen = []

    def slow(url):
        seen.append(threading.current_thread().daemon)
        return [_story(1)]

    monkeypatch.setattr(news, "_fetch_feed", slow)
    news._fetch_all(["https://a.example/f", "https://b.example/f"])
    assert seen and all(seen)


def test_feed_domain_www_and_subdomain_collapse():
    assert news._feed_domain("https://www.wired.com/feed/rss") == "wired.com"
    assert news._feed_domain("https://feeds.arstechnica.com/arstechnica/index") == "arstechnica.com"
    assert news._feed_domain("https://aeon.co/feed") == "aeon.co"


def test_feed_domain_feedburner_uses_path_slug():
    assert news._feed_domain("https://feeds.feedburner.com/RockPaperShotgun") == "RockPaperShotgun"


def _fake_dns(monkeypatch, mapping):
    """Resolves only the named hosts, so _public_host runs for real offline."""

    def getaddrinfo(host, port):
        if host not in mapping:
            raise OSError("no such host")
        return [(None, None, None, None, (addr, 0)) for addr in mapping[host]]

    monkeypatch.setattr(news.socket, "getaddrinfo", getaddrinfo)


class _Requests(list):
    """The (url, headers) pairs fetched, plus the urls whose bodies were read."""

    def __init__(self) -> None:
        super().__init__()
        self.reads: list[str] = []


def _fake_httpx(monkeypatch, routes, max_redirects=3):
    """Scripts httpx2.Client's streamed GET; returns what was fetched and read."""
    requested = _Requests()

    class _Response:
        def __init__(self, url, spec):
            self.url = url
            self._body = spec.get("text", "").encode()
            self.headers = {"content-type": "application/rss+xml", **spec.get("headers", {})}
            location = spec.get("redirect")
            self.is_redirect = location is not None
            self.next_request = SimpleNamespace(url=location) if location else None
            self._error = spec.get("error")

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def raise_for_status(self):
            if self._error is not None:
                raise self._error

        def read(self):
            requested.reads.append(self.url)
            return self._body

    class _Client:
        def __init__(self, follow_redirects):
            assert follow_redirects is False  # minx walks the hops itself
            self.max_redirects = max_redirects

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def stream(self, method, url, headers=None):
            assert method == "GET"
            requested.append((url, headers))
            return _Response(url, routes[url])

    monkeypatch.setattr(news.httpx2, "Client", _Client)
    return requested


def test_http_get_rechecks_the_host_on_every_redirect_hop(monkeypatch):
    hops = {
        "https://a.example/f": {"redirect": "https://b.example/f"},
        "https://b.example/f": {"redirect": "https://c.example/f"},
        "https://c.example/f": {"text": RSS_BODY},
    }
    requested = _fake_httpx(monkeypatch, hops)
    _fake_dns(monkeypatch, {
        host: ["93.184.216.34"] for host in ("a.example", "b.example", "c.example")
    })
    body, headers = news._http_get("https://a.example/f")
    assert body == RSS_BODY.encode()
    assert headers == {"content-type": "application/rss+xml", "content-location": "https://c.example/f"}
    assert [url for url, _ in requested] == list(hops)
    assert requested.reads == ["https://c.example/f"]  # a redirect's own body is never read


def test_http_get_refuses_a_redirect_into_private_space(monkeypatch):
    # the allowlisted host answers with the cloud metadata endpoint; a guard checking only the first url would follow it
    hops = {"https://a.example/f": {"redirect": "http://169.254.169.254/latest/meta-data/"}}
    requested = _fake_httpx(monkeypatch, hops)
    _fake_dns(monkeypatch, {
        "a.example": ["93.184.216.34"],
        "169.254.169.254": ["169.254.169.254"],
    })
    with pytest.raises(ValueError, match="non-public feed host"):
        news._http_get("https://a.example/f")
    assert [url for url, _ in requested] == ["https://a.example/f"]  # never fetched


def test_http_get_refuses_a_non_public_first_host(monkeypatch):
    requested = _fake_httpx(monkeypatch, {})
    _fake_dns(monkeypatch, {"localhost": ["127.0.0.1"]})
    with pytest.raises(ValueError, match="non-public feed host"):
        news._http_get("http://localhost/feed")
    assert requested == []  # refused before the socket, not after


def test_http_get_stops_at_the_transports_own_redirect_limit(monkeypatch):
    hops = {
        f"https://h{i}.example/f": {"redirect": f"https://h{i + 1}.example/f"}
        for i in range(6)
    }
    _fake_httpx(monkeypatch, hops)
    _fake_dns(monkeypatch, {f"h{i}.example": ["93.184.216.34"] for i in range(7)})
    with pytest.raises(ValueError, match="more than 3 redirects"):
        news._http_get("https://h0.example/f")


def test_http_get_surfaces_an_error_status(monkeypatch):
    _fake_httpx(monkeypatch, {"https://a.example/f": {"error": RuntimeError("404")}})
    _fake_dns(monkeypatch, {"a.example": ["93.184.216.34"]})
    with pytest.raises(RuntimeError, match="404"):
        news._http_get("https://a.example/f")


def test_http_get_asks_for_an_uncompressed_body(monkeypatch):
    # a compressed channel lets a hostile host inflate a small response without bound; identity encoding forecloses it
    requested = _fake_httpx(monkeypatch, {"https://a.example/f": {"text": "body"}})
    _fake_dns(monkeypatch, {"a.example": ["93.184.216.34"]})
    news._http_get("https://a.example/f")
    headers = requested[0][1]
    assert headers["Accept-Encoding"] == "identity"
    assert headers["User-Agent"] == news.USER_AGENT


def test_a_compressed_body_is_refused_before_a_byte_is_read(monkeypatch):
    # identity is only asked for; a host that compresses anyway could inflate a small reply without bound
    requested = _fake_httpx(monkeypatch, {
        "https://a.example/f": {"text": "x", "headers": {"content-encoding": "gzip"}},
    })
    _fake_dns(monkeypatch, {"a.example": ["93.184.216.34"]})
    with pytest.raises(ValueError, match="refusing a gzip-encoded feed body"):
        news._http_get("https://a.example/f")
    assert requested.reads == []


def _served(body: bytes):
    return lambda url: (body, {"content-type": "application/rss+xml", "content-location": url})


def test_a_body_naming_a_file_is_parsed_as_data_never_opened(monkeypatch, tmp_path):
    # handed a str or bytes, feedparser opens what the body names; a hostile feed would read the user's files
    planted = tmp_path / "planted.xml"
    planted.write_text(RSS_BODY)
    monkeypatch.setattr(news, "_http_get", _served(str(planted).encode()))
    assert news._fetch_feed("https://www.example.com/feed") == []


def test_a_body_naming_a_url_is_parsed_as_data_never_fetched(monkeypatch):
    fetched = []
    monkeypatch.setattr(news.feedparser.api.http, "get", lambda url, *a, **k: fetched.append(url) or b"")
    monkeypatch.setattr(news, "_http_get", _served(b"http://169.254.169.254/latest/meta-data/"))
    assert news._fetch_feed("https://www.example.com/feed") == []
    assert fetched == []


def test_fetch_feed_parses_rss(monkeypatch):
    monkeypatch.setattr(news, "_http_get", _served(RSS_BODY.encode()))
    stories = news._fetch_feed("https://www.example.com/feed")
    assert len(stories) == 2
    first = stories[0]
    assert first["title"] == "Story One"
    assert first["link"] == "https://example.com/1"
    assert first["published"].startswith("Mon, 06 Jul 2026")
    assert first["summary"] == "Hello & goodbye"  # tags stripped, entity unescaped
    assert first["source_domain"] == "example.com"


def test_fetch_feed_atom_falls_back_to_updated(monkeypatch):
    monkeypatch.setattr(news, "_http_get", _served(ATOM_BODY.encode()))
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
    out = news.fetch_news(["news"])
    total = len(news.CATEGORY_FEEDS["news"])
    assert out.startswith(f"Sources ({total}/{total} feeds, 2 stories): alpha.com, beta.org")
    assert "Title: Story 1\nSource: alpha.com\nLink: https://alpha.com/1" in out
    assert "Published: 2026-07-06\nSummary: Summary 2" in out


def test_fetch_news_returns_every_story(monkeypatch):
    stories = [_story(n) for n in range(150)]
    monkeypatch.setattr(news, "_fetch_all", lambda feeds: (stories, len(feeds)))
    out = news.fetch_news(["news"])
    assert "150 stories" in out
    assert out.count("Title: ") == 150


def test_fetch_news_merges_and_dedupes_categories(monkeypatch):
    seen: list[list[str]] = []

    def fake_fetch_all(feeds):
        seen.append(list(feeds))
        return [_story(1)], len(feeds)

    monkeypatch.setattr(news, "_fetch_all", fake_fetch_all)
    news.fetch_news(["finance", "news", "news"])
    expected = list(news.CATEGORY_FEEDS["news"]) + list(news.CATEGORY_FEEDS["finance"])
    assert seen == [expected]  # duplicates collapsed, dict order kept


def test_fetch_news_error_paths(monkeypatch):
    assert news.fetch_news([]).startswith("error: no categories")
    assert news.fetch_news(["sports"]).startswith("error: unknown categories: sports")
    monkeypatch.setattr(news, "_fetch_all", lambda feeds: ([], 0))
    out = news.fetch_news(["games"])
    total = len(news.CATEGORY_FEEDS["games"])
    assert out == f"error: no stories retrieved (0/{total} feeds answered)"


def test_call_function_routes_fetch_news(monkeypatch):
    monkeypatch.setattr(news, "_fetch_all", lambda feeds: ([_story(1)], len(feeds)))
    out = bt.call_function("fetch_news", json.dumps({"categories": ["news"]}))
    assert out.startswith("Sources (")
    assert "Title: Story 1" in out


def test_news_definition_is_strict():
    params = news.TOOL["parameters"]
    assert params["additionalProperties"] is False
    assert sorted(params["required"]) == sorted(params["properties"])
    assert params["properties"]["categories"]["items"]["enum"] == ["news", "games", "finance"]


def test_toolkit_gates_news_tool():
    on = Settings()
    assert news.TOOL in toolkit.build_tools(on)
    off = Settings()
    off.enabled_tools.discard("news")
    assert news.TOOL not in toolkit.build_tools(off)
