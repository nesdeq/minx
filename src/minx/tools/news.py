"""fetch_news over a fixed allowlist of RSS feeds by category; the bangs route here by the tool description, never by parsing."""

from __future__ import annotations

import html
import io
import ipaddress
import re
import socket
import threading
from urllib.parse import urlparse

import feedparser
import httpx2

# Windows Chrome is the most accepted UA.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
)

# a compressed body could inflate far past the bytes that crossed the wire, so identity is asked for and any other encoding refused unread
_IDENTITY_ENCODING = {"Accept-Encoding": "identity"}

# Curated feed tables.
CATEGORY_FEEDS: dict[str, tuple[str, ...]] = {
    "news": (
        "https://venturebeat.com/feed/",
        "https://feeds.arstechnica.com/arstechnica/index",
        "https://www.wired.com/feed/rss",
        "https://www.techdirt.com/techdirt_rss.xml",
        "https://techcrunch.com/feed/",
        "http://rss.slashdot.org/Slashdot/slashdotMain",
        "https://www.heise.de/rss/heise-atom.xml",
        "https://rss.nytimes.com/services/xml/rss/nyt/HomePage.xml",
        "https://www.theverge.com/rss/index.xml",
        # Science & Ideas
        "https://api.quantamagazine.org/feed/",
        "https://www.noemamag.com/feed/",
        "https://aeon.co/feed",
        "https://nautil.us/feed/",
        "https://www.symmetrymagazine.org/feed",
        # Culture & Essays
        "https://thepointmag.com/feed/",
        "https://asteriskmag.com/feed",
        "https://www.nplusonemag.com/feed/",
        "https://harpers.org/feed/",
        "https://solar.lowtechmagazine.com/feeds/all-en.atom.xml",
        "http://www.publicbooks.org/feed",
        "https://www.thenewatlantis.com/feed",
    ),
    "games": (
        # German Gaming
        "https://www.gamestar.de/rss/gaming.rss",
        "https://www.gamersglobal.de/rss.xml",
        "https://gaming-grounds.de/feed",
        # US Gaming
        "https://feeds.feedburner.com/RockPaperShotgun",
        "https://www.polygon.com/rss/index.xml",
        "https://kotaku.com/rss",
        "https://www.pcgamer.com/rss",
        "https://feeds.ign.com/ign/all",
        "https://www.gamespot.com/feeds/game-news",
        # Industry News
        "https://www.gamesindustry.biz/feed/news",
    ),
    "finance": (
        # Major Financial News
        "https://feeds.bloomberg.com/markets/news.rss",
        "https://feeds.a.dj.com/rss/RSSMarketsMain.xml",
        "https://feeds.a.dj.com/rss/WSJcomUSBusiness.xml",
        "https://www.ft.com/rss/home",
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",
        "https://feeds.marketwatch.com/marketwatch/marketpulse",
        "https://feeds.marketwatch.com/marketwatch/topstories",
        # Stock Market & Investing
        "https://seekingalpha.com/feed.xml",
        "https://finance.yahoo.com/news/rssindex",
        "https://www.fool.com/feeds/index.aspx",
        "https://www.benzinga.com/feed",
        # Business & Economy
        "https://www.economist.com/finance-and-economics/rss.xml",
        "https://www.forbes.com/business/feed/",
        "https://www.businessinsider.com/rss",
        "https://qz.com/feed",
        "https://fortune.com/feed/",
        # Analysis & Commentary
        "https://www.ft.com/alphaville?format=rss",
        "https://www.calculatedriskblog.com/feeds/posts/default?alt=rss",
        "https://www.nakedcapitalism.com/feed",
        "https://feeds.feedburner.com/zerohedge/feed",
        # Central Banks
        "https://www.federalreserve.gov/feeds/press_all.xml",
        "https://www.ecb.europa.eu/rss/press.html",
        # Crypto/Fintech
        "https://www.coindesk.com/arc/outboundfeeds/rss/",
        "https://www.theblock.co/rss.xml",
        # International
        "https://asia.nikkei.com/rss/feed/nar",
        "https://www.scmp.com/rss/91/feed",
    ),
}

_TAG_RE = re.compile(r"<[^>]+>")


def _clean_html(text: str) -> str:
    """A feed summary as one plain line, unescaped before the tags go so a double-encoded tag cannot survive."""
    if not text:
        return ""
    return " ".join(_TAG_RE.sub(" ", html.unescape(text)).split())


def _feed_domain(url: str) -> str:
    """Source name for a feed: feedburner by its path slug, the rest by their last two host labels."""
    try:
        parsed = urlparse(url)
        # hostname drops userinfo and lowercases; netloc would leak credentials
        domain = parsed.hostname or ""
        if "feedburner.com" in domain:
            return parsed.path.strip("/").split("/")[0]
        prefix = "www."
        domain = domain.removeprefix(prefix)
        parts = domain.split(".")
        return ".".join(parts[-2:]) if len(parts) > 2 else domain
    except ValueError:
        return url.replace("https://", "").replace("http://", "").split("/")[0]


def _public_host(url: str) -> bool:
    """True when every address the host resolves to is public, so a hijacked or redirecting feed cannot reach private space."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    try:
        infos = socket.getaddrinfo(parsed.hostname, None)
    except OSError:
        return False
    return bool(infos) and all(
        ipaddress.ip_address(sockaddr[0]).is_global
        for *_, sockaddr in infos
    )


def _http_get(url: str) -> tuple[bytes, dict[str, str]]:
    """One feed body and the headers feedparser decodes it by, redirects walked by hand so _public_host checks every hop first."""
    # the bounds are httpx2's per-operation timeout, which a host dripping bytes keeps alive, and its redirect limit; Ctrl+C ends the rest
    headers = {"User-Agent": USER_AGENT, **_IDENTITY_ENCODING}
    with httpx2.Client(follow_redirects=False) as client:
        for _ in range(client.max_redirects + 1):
            if not _public_host(url):
                raise ValueError(f"refusing a non-public feed host: {url}")
            with client.stream("GET", url, headers=headers) as resp:
                if resp.is_redirect and resp.next_request is not None:
                    url = str(resp.next_request.url)
                    continue
                resp.raise_for_status()
                encoding = resp.headers.get("content-encoding", "identity").strip().lower()
                if encoding not in ("", "identity"):
                    raise ValueError(f"refusing a {encoding}-encoded feed body: {url}")
                return resp.read(), {
                    "content-type": resp.headers.get("content-type", ""),
                    "content-location": str(resp.url),
                }
    raise ValueError(f"more than {client.max_redirects} redirects: {url}")


def _fetch_feed(url: str) -> list[dict]:
    """Stories of one feed; raises on fetch failure (the batch collector counts)."""
    body, headers = _http_get(url)
    # a stream, never the text: feedparser fetches a str that looks like a URL and opens one that names a file
    feed = feedparser.parse(io.BytesIO(body), response_headers=headers)
    domain = _feed_domain(url)
    return [
        {
            "title": entry.get("title", "No title"),
            "link": entry.get("link", ""),
            # short-circuit: probing "updated" here trips feedparser's issue-310 shim
            "published": entry.get("published") or entry.get("updated") or "No date",
            "summary": _clean_html(entry.get("summary", "No summary available")),
            "source_domain": domain,
        }
        for entry in feed.entries
    ]


def _fetch_all(feeds: list[str]) -> tuple[list[dict], int]:
    """Every feed on its own daemon thread, joined without a deadline; returns (stories, feeds answered)."""
    stories: list[dict] = []
    answered = 0
    lock = threading.Lock()

    def worker(url: str) -> None:
        nonlocal answered
        try:
            fetched = _fetch_feed(url)
        except Exception:
            return  # one dead feed must not kill the batch
        with lock:
            stories.extend(fetched)
            answered += 1

    threads = [threading.Thread(target=worker, args=(url,), daemon=True) for url in feeds]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return stories, answered


_STORY_FIELDS = (
    ("Title", "title"),
    ("Source", "source_domain"),
    ("Link", "link"),
    ("Published", "published"),
    ("Summary", "summary"),
)


def _format_story(story: dict) -> str:
    return "\n".join(f"{label}: {story[key]}" for label, key in _STORY_FIELDS)


def fetch_news(categories: list[str]) -> str:
    """Every story of the requested categories in labelled blocks under a sources header; errors return as strings."""
    if not categories:
        return "error: no categories given; expected at least one of news, games, finance"
    unknown = sorted(set(categories) - set(CATEGORY_FEEDS))
    if unknown:
        return (
            f"error: unknown categories: {', '.join(unknown)}; "
            "expected news, games, finance"
        )
    # Dict-order iteration dedupes repeated categories deterministically.
    feeds: list[str] = []
    for category, urls in CATEGORY_FEEDS.items():
        if category in categories:
            feeds.extend(urls)
    stories, answered = _fetch_all(feeds)
    if not stories:
        return f"error: no stories retrieved ({answered}/{len(feeds)} feeds answered)"
    domains = sorted({s["source_domain"] for s in stories})
    header = (
        f"Sources ({answered}/{len(feeds)} feeds, {len(stories)} stories): "
        + ", ".join(domains)
    )
    return header + "\n\n" + "\n\n".join(_format_story(s) for s in stories)


EPHEMERAL = True

TOOL: dict = {
    "type": "function",
    "name": "fetch_news",
    "description": (
        "Fetch current stories from curated RSS feeds and answer from them. "
        "Each bang selects exactly one category: !news -> news (tech, science, "
        "world), !games -> games (gaming press), !finance -> finance (markets, "
        "business). When a message carries a bang, call fetch_news immediately "
        "with only the categories the user actually typed (a message with just "
        "!news means categories=[\"news\"]); never add a category the user did "
        "not ask for, and never explain the command. It returns every story from "
        "every feed, so read the whole result and answer with a thorough rundown "
        "that spans the breadth of what came back, grouped by theme under a ## "
        "heading each, bolding the key names and numbers a reader scans for, and "
        "naming sources in plain prose."
    ),
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": {
            "categories": {
                "type": "array",
                "items": {"type": "string", "enum": ["news", "games", "finance"]},
                "description": "Feed categories to fetch, at least one.",
            },
        },
        "required": ["categories"],
        "additionalProperties": False,
    },
}


def run(args: dict) -> str:
    return fetch_news(args["categories"])
