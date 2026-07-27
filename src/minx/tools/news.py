"""Curated RSS aggregation behind the fetch_news function tool.

Curated feed tables, parallel
fetch under one wall-clock deadline, HTML-cleaned summaries, and labelled
story blocks under a sources header. The user's !news / !games / !finance
bang commands route here by instruction (engine.build_request tells the
model to call fetch_news), so the harness never parses bangs itself. Feeds
are a fixed allowlist and the tool takes only category names, so no
model-controlled URL is ever fetched.
"""

from __future__ import annotations

import html
import ipaddress
import queue
import re
import socket
import threading
import time
from urllib.parse import urlparse

import feedparser
import httpx

# Windows Chrome is the most accepted UA.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
)

FEED_FETCH_TIMEOUT_SECONDS = 15.0  # per-feed HTTP budget
FETCH_DEADLINE_SECONDS = 20.0  # wall-clock for the whole batch
FETCH_WORKERS = 10  # parallel feed fetches

# decompressed body cap per feed: httpx inflates a compressed response with no
# bound of its own, so a hostile host can expand a small payload without limit
FEED_BYTE_LIMIT = 10_000_000

# redirect hops allowed per feed; feedburner and rss.* hosts need one or two
FEED_MAX_REDIRECTS = 5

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
    """Feed summaries arrive as HTML fragments: unescape entities, strip tags,
    collapse whitespace to one line.

    Unescaping first is what makes the strip total: a double-encoded feed (a
    real CMS quirk) reaches here with its markup still entity-encoded, and
    stripping before unescaping would hand the model a live tag."""
    if not text:
        return ""
    return " ".join(_TAG_RE.sub(" ", html.unescape(text)).split())


def _feed_domain(url: str) -> str:
    """Readable source name for a feed URL: feedburner feeds go by their path
    slug, others by their last two host labels."""
    try:
        parsed = urlparse(url)
        # hostname drops userinfo and lowercases; netloc would leak credentials
        domain = parsed.hostname or ""
        if "feedburner.com" in domain:
            return parsed.path.strip("/").split("/")[0]
        if domain.startswith("www."):
            domain = domain[4:]
        parts = domain.split(".")
        return ".".join(parts[-2:]) if len(parts) > 2 else domain
    except ValueError:
        return url.replace("https://", "").replace("http://", "").split("/")[0]


def _public_host(url: str) -> bool:
    """True when every address the URL's host resolves to is publicly routable.
    The feed table is a fixed allowlist, but an allowlisted host can be hijacked
    or can redirect; without this check that host reaches loopback, RFC1918, and
    cloud metadata endpoints on minx's behalf."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    try:
        infos = socket.getaddrinfo(parsed.hostname, None)
    except OSError:
        return False
    return bool(infos) and all(
        ipaddress.ip_address(info[4][0]).is_global for info in infos
    )


def _http_get(url: str) -> str:
    """One feed body. Redirects are walked by hand (feedburner and rss.* hosts
    301) so every hop is re-checked against _public_host, and the body is read
    under a byte cap so a compressed response cannot expand without bound."""
    with httpx.Client(
        follow_redirects=False, timeout=FEED_FETCH_TIMEOUT_SECONDS
    ) as client:
        for _ in range(FEED_MAX_REDIRECTS + 1):
            if not _public_host(url):
                raise ValueError(f"refusing a non-public feed host: {url}")
            with client.stream(
                "GET", url, headers={"User-Agent": USER_AGENT}
            ) as resp:
                if resp.is_redirect and resp.next_request is not None:
                    url = str(resp.next_request.url)
                    continue
                resp.raise_for_status()
                encoding = resp.encoding or "utf-8"
                chunks: list[bytes] = []
                size = 0
                for chunk in resp.iter_bytes():
                    size += len(chunk)
                    if size > FEED_BYTE_LIMIT:
                        raise ValueError(
                            f"feed body exceeded {FEED_BYTE_LIMIT:,} bytes: {url}"
                        )
                    chunks.append(chunk)
            return b"".join(chunks).decode(encoding, errors="replace")
    raise ValueError(f"more than {FEED_MAX_REDIRECTS} redirects: {url}")


def _fetch_feed(url: str) -> list[dict]:
    """Stories of one feed; raises on fetch failure (the batch collector counts)."""
    feed = feedparser.parse(_http_get(url))
    domain = _feed_domain(url)
    return [
        {
            "title": entry.get("title", "No title"),
            "link": entry.get("link", ""),
            # short-circuit: probing "updated" on a published-only entry trips
            # feedparser's noisy issue-310 deprecation shim
            "published": entry.get("published") or entry.get("updated") or "No date",
            "summary": _clean_html(entry.get("summary", "No summary available")),
            "source_domain": domain,
        }
        for entry in feed.entries
    ]


def _fetch_all(feeds: list[str]) -> tuple[list[dict], int]:
    """Fetches every feed in parallel under one wall-clock deadline; returns
    (stories in completion order, feeds answered). Failed or overdue feeds are
    dropped and surface only in the answered count.

    The workers are daemon threads, not a ThreadPoolExecutor: the executor
    registers an atexit hook that joins every worker it ever started, so one
    stuck feed would hold the whole process open at exit long after the batch
    deadline passed. A daemon thread really does die with the process."""
    pending: queue.Queue[str] = queue.Queue()
    for url in feeds:
        pending.put(url)
    stories: list[dict] = []
    answered = 0
    lock = threading.Lock()

    def worker() -> None:
        nonlocal answered
        while True:
            try:
                url = pending.get_nowait()
            except queue.Empty:
                return
            try:
                fetched = _fetch_feed(url)
            except Exception:
                continue  # one dead feed must not kill the batch
            with lock:
                stories.extend(fetched)
                answered += 1

    workers = [
        threading.Thread(target=worker, daemon=True)
        for _ in range(min(FETCH_WORKERS, len(feeds)))
    ]
    for thread in workers:
        thread.start()
    deadline = time.monotonic() + FETCH_DEADLINE_SECONDS
    for thread in workers:
        thread.join(max(0.0, deadline - time.monotonic()))
    with lock:
        return list(stories), answered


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
    """Aggregates every story of the requested categories into labelled story
    blocks under a sources header; errors return as strings the model can
    react to."""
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
    for category in CATEGORY_FEEDS:
        if category in categories:
            feeds.extend(CATEGORY_FEEDS[category])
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
