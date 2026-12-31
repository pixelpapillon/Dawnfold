"""Public feeds, local topic suggestions and newspaper selection."""

import hashlib
import re
import unicodedata
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import selection
from .core import Invalid
from .dsh import user_messages
from .inputs import turns
from .retry import is_transient
from .sources import clean_text, fetch

TOPICS = {
    "world": ("World", "diplomacy,foreign policy,election,elections,geopolitics,united nations,国际,外交,國際"),
    "economy": ("Business", "business,economy,economic,finance,markets,trade,inflation,jobs,startups,经济,經濟,金融,商业,商業"),
    "technology": ("Technology", "technology,AI,artificial intelligence,computing,semiconductors,chips,software,open source,programming,Codex,OpenCode,Claude Code,DeepSeek Harness,科技,编程,人工智能,芯片,晶片,開源"),
    "science": ("Science & Health", "science,health,medicine,physics,biology,astronomy,NASA,space,telescope,scientists,科学,科學,太空,医学,健康"),
    "climate": ("Climate", "climate,environment,conservation,renewables,wildlife,carbon,carbon emissions,ecology,气候,氣候,环境,環境,生态,生態"),
    "culture": ("Culture", "culture,art,arts,archaeology,books,film,cinema,music,gaming,food,museum,exhibition,文化,艺术,藝術,电影,電影,游戏,遊戲"),
    "society": ("Society", "society,cities,urban,public transit,public transport,housing,education,schools,communities,architecture,社会,社會,城市,公共交通,住房,教育,社区,社區"),
}

# A source can declare its broad section. Item tags and headline improve mixed feeds.
FEEDS = {
    "bbc": ("BBC News", "https://feeds.bbci.co.uk/news/world/rss.xml", "world", "article"),
    "bbc-business": ("BBC News · Business", "https://feeds.bbci.co.uk/news/business/rss.xml", "economy", "article"),
    "dw": ("DW", "https://rss.dw.com/rdf/rss-en-all", "world", "article"),
    "global-voices": ("Global Voices", "https://globalvoices.org/feed/", "society", "article"),
    "guardian-environment": ("The Guardian · Environment", "https://www.theguardian.com/uk/environment/rss", "climate", "article"),
    "guardian-culture": ("The Guardian · Culture", "https://www.theguardian.com/uk/culture/rss", "culture", "article"),
    "guardian-society": ("The Guardian · Society", "https://www.theguardian.com/society/rss", "society", "article"),
    "quanta": ("Quanta Magazine", "https://www.quantamagazine.org/feed/", "science", "article"),
    "smithsonian": ("Smithsonian Magazine", "https://www.smithsonianmag.com/rss/latest_articles/", "culture", "article"),
    "ars": ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/index", "technology", "article"),
    "ieee": ("IEEE Spectrum", "https://spectrum.ieee.org/feeds/feed.rss", "technology", "article"),
    "ted": ("TED-Ed", "https://www.youtube.com/feeds/videos.xml?channel_id=UCsooa4yRKGN_zEE8iknghZA",
            "science", "video"),
    # Optional examples: unlike DEFAULT_FEEDS, these are never enabled by
    # default or written into an existing user configuration.
    "github-codex": ("GitHub Releases · OpenAI Codex", "https://github.com/openai/codex/releases.atom",
                    "technology", "article"),
    "github-claude-code": ("GitHub Releases · Claude Code", "https://github.com/anthropics/claude-code/releases.atom",
                           "technology", "article"),
    "github-opencode": ("GitHub Releases · OpenCode", "https://github.com/anomalyco/opencode/releases.atom",
                        "technology", "article"),
}
_PUBLIC_FEEDS = FEEDS.copy()
DEFAULT_FEEDS = [key for key in FEEDS if key not in {"ted", "github-codex",
                                                      "github-claude-code", "github-opencode"}]
TOPIC_NEIGHBORS = selection.TOPIC_NEIGHBORS
ARCHIVED_SOURCES = {
    "rfi": "Radio France Internationale", "chinanews": "China News Service", "reporter": "The Reporter",
    "initium": "Initium Media", "nyt": "The New York Times", "pansci": "PanSci",
    "sspai": "SSPAI", "solidot": "Solidot", "gcores": "Gcores",
}
EXPLORATION = selection.EXPLORATION
ISSUE_SIZE = selection.ISSUE_SIZE
WORLD_SLOTS = selection.WORLD_SLOTS
TOPIC_PATTERNS = {
    key: re.compile("|".join(
        r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])"
        if term.isascii() else re.escape(term)
        for term in terms.split(",")
    ), re.IGNORECASE)
    for key, (_, terms) in TOPICS.items()
}


def configured_feeds(environ=None):
    """Return the public feed metadata (the argument is kept for compatibility)."""
    return _PUBLIC_FEEDS.copy()


def identify(text):
    return [key for key, pattern in TOPIC_PATTERNS.items() if pattern.search(text)]


def clean_prompt(text):
    text = re.sub(r"(?s)```.*?(?:```|$)", " ", text[:8000])
    text = re.sub(r"(?m)^[ \t]*>[^\n]*", " ", text)
    return re.sub(r"https?://\S+|\b\S+@\S+\b", " ", text).strip()


def suggest_topics(text, source):
    if source == "text":
        parts = text.splitlines()
    elif source == "dsh":
        parts = list(user_messages(text))
    elif source in ("codex", "claude", "opencode", "work"):
        try:
            parts = [prompt for prompt, _ in turns(text.lstrip("\ufeff"), source)]
        except (Invalid, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            raise Invalid("Couldn't read this conversation format. Check the source or paste your own messages.") from exc
    else:
        raise Invalid("Choose a conversation format.")
    return rank_topics(parts)


def rank_topics(parts):
    score = {}
    for line in set(parts):
        line = clean_prompt(line)
        if line.lstrip().startswith(("`", "<", "助手：", "助手:", "Assistant:")):
            continue
        for topic in identify(line):
            score[topic] = score.get(topic, 0) + 1
    return sorted(score, key=lambda topic: (-score[topic], topic))


def _readable(value):
    value = clean_text(value)
    value = "".join(char for char in value if char.isspace() or unicodedata.category(char)[0] != "C")
    return " ".join(value.split())


def plain(value, limit):
    value = _readable(value)
    return value if len(value) <= limit else value[:limit - 1].rstrip() + "…"


SUMMARY_LIMIT = 210


def canonical(link):
    if len(link) > 2000 or any(char.isspace() for char in link):
        return ""
    url = urlsplit(link)
    if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
        return ""
    query = [
        (key, value) for key, value in parse_qsl(url.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in ("fbclid", "gclid")
    ]
    return urlunsplit(("https", url.netloc.lower(), url.path or "/", urlencode(query), ""))


def children(node, names):
    return [child for child in node if child.tag.rsplit("}", 1)[-1] in names]


def first_text(node, *names):
    for name in names:
        for child in children(node, (name,)):
            value = "".join(child.itertext()).strip()
            if value:
                return value
    return ""


def parse_date(value):
    try:
        date = datetime.fromisoformat(value)
    except ValueError:
        date = parsedate_to_datetime(value)
    return int(date.replace(tzinfo=date.tzinfo or UTC).timestamp())


def github_release_url(key, url):
    """Keep only release links for the repository subscribed by ``key``."""
    if not key.startswith("github-"):
        return url
    feed = urlsplit(FEEDS[key][1])
    repo = feed.path.removesuffix("/releases.atom")
    parsed = urlsplit(url)
    if parsed.hostname != "github.com" or not parsed.path.startswith(f"{repo}/releases/tag/"):
        return ""
    return url


def parse_feed(key, xml):
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", xml, re.IGNORECASE):
        raise Invalid("Feed contains an unsupported entity declaration.")
    _, _, default_topic, kind = _PUBLIC_FEEDS[key]
    root = ET.fromstring(xml)
    layout = root.tag.rsplit("}", 1)[-1].lower()
    if layout not in ("rss", "rdf", "feed"):
        raise Invalid("Unsupported feed format.")
    stories = []
    for node in (n for n in root.iter() if n.tag.rsplit("}", 1)[-1] in ("item", "entry")):
        if len(stories) >= 45:
            break
        try:
            title = plain(first_text(node, "title"), 160)
            if key.startswith("github-"):
                project = FEEDS[key][0].split(" · ", 1)[-1]
                if title and project.casefold() not in title.casefold():
                    title = plain(f"{project}: {title}", 160)
            link = next((child.get("href") for child in children(node, ("link",))
                         if child.get("href") and child.get("rel", "alternate") == "alternate"), "")
            url = github_release_url(key, canonical(link or first_text(node, "link")))
            if not title or not url:
                continue
            published = parse_date(first_text(node, "pubDate", "published", "date", "updated"))
            description = first_text(node, "description", "summary", "encoded", "content")
            if not description and kind == "video":
                description = next((child.text or "" for child in node.iter()
                                    if child.tag.endswith("}description")), "")
            raw_summary = _readable(description)
            summary = (raw_summary if len(raw_summary) <= SUMMARY_LIMIT
                       else raw_summary[:SUMMARY_LIMIT - 1].rstrip() + "…")
            summary_truncated = len(raw_summary) > SUMMARY_LIMIT
            if len(summary) <= len(title) + 13 and title in summary:
                summary = ""
                summary_truncated = False
            categories = " ".join((child.text or child.get("term", ""))
                                  for child in children(node, ("category",)))
            topics = identify(title) or identify(categories) or identify(summary) or [default_topic]
            if default_topic in topics:
                topics.remove(default_topic)
                topics.insert(0, default_topic)
            stories.append({
                "id": hashlib.sha256(url.encode()).hexdigest()[:24],
                "url": url, "title": title, "summary": summary, "at": published,
                "source": key, "topics": topics, "kind": kind,
                "summaryTruncated": summary_truncated,
            })
        except (TypeError, ValueError, OverflowError, OSError):
            continue
    return stories


class FeedFailure:
    """Retry metadata for a failed feed fetch.

    ``retryable`` is true for transient transport, HTTP, and parse failures.
    ``retry_after`` keeps the server's ``Retry-After`` header value (seconds or
    an HTTP date) looked up case-insensitively in ``error.headers``. The value
    is preserved for hard failures too, but only transient failures turn it
    into a retry time in :mod:`patchcue.retry`.
    """

    def __init__(self, error):
        self.retryable = is_transient(error) or isinstance(error, (ConnectionError, ET.ParseError))
        self.retry_after = None
        headers = getattr(error, "headers", None)
        if headers:
            self.retry_after = headers.get("Retry-After")
            if self.retry_after is None:
                self.retry_after = next(
                    (value for name, value in headers.items()
                     if str(name).lower() == "retry-after"),
                    None,
                )


def collect(keys, loader=fetch):
    feeds = configured_feeds()
    keys = [key for key in keys if key in feeds]

    def load(key):
        try:
            return key, parse_feed(key, loader(feeds[key][1]))
        except (Invalid, ValueError, OSError, ET.ParseError, HTTPException) as error:
            return key, FeedFailure(error)

    with ThreadPoolExecutor(max_workers=6) as pool:
        return dict(pool.map(load, keys))


def comparable_title(title):
    return selection.comparable_title(title)


def title_pairs(text):
    return selection.title_pairs(text)


def group_stories(stories):
    return selection.group_stories(stories, feeds=configured_feeds())


def publisher(story):
    return selection.publisher(story, configured_feeds())


def select_issue(stories, prefs, hidden, now, *, context=None, less=(), previously_read=(),
                 world_slots=0, affinity=None, followups=None):
    return selection.select_issue(
        stories, prefs, hidden, now, context=context, less=less,
        previously_read=previously_read, world_slots=world_slots, feeds=configured_feeds(),
        affinity=affinity, followups=followups,
    )


def import_text(payload):
    """Use the existing explicit conversation adapters; do not retain text."""
    text, source = payload.get("text", ""), payload.get("source", "text")
    if not isinstance(text, str) or not isinstance(source, str):
        raise Invalid("Invalid conversation format.")
    if source == "text":
        text = re.sub(r"(?s)```.*?(?:```|$)", " ", text)
    return suggest_topics(text, source)
