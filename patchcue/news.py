"""Public feeds, local topic suggestions and newspaper selection."""

import hashlib
import io
import json
import re
import unicodedata
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .core import DAY, Invalid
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
}
DEFAULT_FEEDS = [key for key in FEEDS if key != "ted"]
TOPIC_NEIGHBORS = {
    "world": ("economy", "society"),
    "economy": ("world", "technology", "society"),
    "technology": ("science", "economy"),
    "science": ("technology", "climate"),
    "climate": ("science", "society"),
    "culture": ("society",),
    "society": ("world", "economy", "climate", "culture"),
}
ARCHIVED_SOURCES = {
    "rfi": "Radio France Internationale", "chinanews": "China News Service", "reporter": "The Reporter",
    "initium": "Initium Media", "nyt": "The New York Times", "pansci": "PanSci",
    "sspai": "SSPAI", "solidot": "Solidot", "gcores": "Gcores",
}
EXPLORATION = (0, 1, 2, 3)
ISSUE_SIZE = 6
WORLD_SLOTS = 2
HEADLINE_EQUIVALENTS = {
    "川普": "特朗普", "美國": "美国", "美对": "美国对", "發動": "发动",
    "攻擊": "打击", "攻击": "打击", "稱": "称", "宣佈": "宣布",
    "特朗普称": "特朗普", "發現": "发现",
    "臺灣": "台湾", "台灣": "台湾", "國會": "国会", "總統": "总统", "對": "对",
}
TOPIC_PATTERNS = {
    key: re.compile("|".join(
        r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])"
        if term.isascii() else re.escape(term)
        for term in terms.split(",")
    ), re.I)
    for key, (_, terms) in TOPICS.items()
}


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
    score = {}
    for line in set(parts):
        line = clean_prompt(line)
        if line.lstrip().startswith(("`", "<", "助手：", "助手:", "Assistant:")):
            continue
        for topic in identify(line):
            score[topic] = score.get(topic, 0) + 1
    return sorted(score, key=lambda topic: (-score[topic], topic))


def plain(value, limit):
    value = clean_text(value)
    value = "".join(char for char in value if char.isspace() or unicodedata.category(char)[0] != "C")
    value = " ".join(value.split())
    return value if len(value) <= limit else value[:limit - 1].rstrip() + "…"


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


def parse_feed(key, xml):
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", xml, re.I):
        raise Invalid("Feed contains an unsupported entity declaration.")
    _, _, default_topic, kind = FEEDS[key]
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
            link = next((child.get("href") for child in children(node, ("link",))
                         if child.get("href") and child.get("rel", "alternate") == "alternate"), "")
            url = canonical(link or first_text(node, "link"))
            if not title or not url:
                continue
            published = parse_date(first_text(node, "pubDate", "published", "date", "updated"))
            description = first_text(node, "description", "summary", "encoded")
            if not description and kind == "video":
                description = next((child.text or "" for child in node.iter()
                                    if child.tag.endswith("}description")), "")
            summary = plain(description, 210)
            if len(summary) <= len(title) + 13 and title in summary:
                summary = ""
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
    def load(key):
        try:
            return key, parse_feed(key, loader(FEEDS[key][1]))
        except (ValueError, OSError, ET.ParseError, HTTPException) as error:
            return key, FeedFailure(error)

    with ThreadPoolExecutor(max_workers=6) as pool:
        return dict(pool.map(load, keys))


def comparable_title(title):
    text = unicodedata.normalize("NFKC", title).lower()
    for original, equivalent in HEADLINE_EQUIVALENTS.items():
        text = text.replace(original, equivalent)
    return re.sub(r"[^\w]", "", text)


def title_pairs(text):
    return {text[i:i + 2] for i in range(len(text) - 1)}


def group_stories(stories):
    groups = []
    seen = set()
    # Assign each title bigram a bit shared by all stories in this grouping.
    positions = {}
    for story in stories:
        if story["id"] in seen:
            continue
        seen.add(story["id"])
        title = comparable_title(story["title"])
        pairs = title_pairs(title)
        signature = 0
        for pair in pairs:
            signature |= 1 << positions.setdefault(pair, len(positions))
        pair_count = len(pairs)
        for primary, main_title, other_signature, other_count, coverage in groups:
            if abs(primary["at"] - story["at"]) > 2 * DAY:
                continue
            shorter, longer = (title, main_title) if len(title) <= len(main_title) else (main_title, title)
            related = len(shorter) >= 12 and shorter in longer
            if not related and pair_count >= 7:
                overlap = (signature & other_signature).bit_count()
                union = pair_count + other_count - overlap
                related = overlap >= 0.58 * union
            if related:
                if publisher(primary) != publisher(story) and len(coverage) < 2:
                    coverage.append({k: story[k] for k in ("url", "source", "title")})
                break
        else:
            groups.append((story, title, signature, pair_count, []))
    return [dict(story, coverage=coverage) for story, _, _, _, coverage in groups]

def publisher(story):
    return FEEDS[story["source"]][0].split(" · ", 1)[0]


def select_issue(stories, prefs, hidden, now, *, context=None, less=(), previously_read=(),
                 world_slots=0):
    following, mute = set(prefs["topics"]), set(prefs["muted"])
    context = context or {}
    recurring = set(context.get("recurring", ())) - mute
    projects = {topic: label for topic, label in context.get("recent", {}).items() if topic not in mute}
    focus = list(dict.fromkeys([*prefs["topics"], *sorted(recurring), *projects]))
    keywords = []
    for term in prefs.get("keywords", ()):
        pattern = re.escape(term)
        if term.isascii():
            pattern = r"(?<![a-zA-Z0-9])" + pattern + r"(?![a-zA-Z0-9])"
        keywords.append((term, re.compile(pattern, re.I)))
    candidates = group_stories(sorted(
        (story for story in stories
         if -300 <= now - story["at"] <= 7 * DAY and not mute.intersection(story["topics"])
         and story["id"] not in hidden and story["id"] not in previously_read),
        key=lambda s: (-s["at"], s["id"]),
    ))
    regular, adjacent, outside, repeat_interest, recent_work, matches_keywords = [], [], [], [], [], []
    for story in candidates:
        matches = [topic for topic in prefs["topics"] if topic in story["topics"]]
        keyword = next((term for term, pattern in keywords
                        if pattern.search(story["title"]) or pattern.search(story["summary"])), None)
        project_topic = next((topic for topic in story["topics"] if topic in projects), None)
        recurring_topic = next((topic for topic in story["topics"] if topic in recurring), None)
        if keyword:
            matches_keywords.append(dict(story, topic=(matches or story["topics"])[0],
                                         reason="keyword", keyword=keyword))
        elif matches:
            article = dict(story, topic=matches[0], reason="follow")
            if matches[0] in projects:
                article["project"] = projects[matches[0]]
            regular.append(article)
        elif recurring_topic:
            repeat_interest.append(dict(story, topic=recurring_topic, reason="recurring"))
        elif project_topic:
            recent_work.append(dict(story, topic=project_topic, reason="project", project=projects[project_topic]))
        elif focus:
            bridge = next(
                ((followed, topic) for followed in focus for topic in story["topics"]
                 if topic in TOPIC_NEIGHBORS[followed]), None,
            )
            if bridge:
                followed, topic = bridge
                adjacent.append(dict(story, topic=topic, reason="explore",
                                     discovery="adjacent", via=followed))
            else:
                outside.append(dict(story, topic=story["topics"][0], reason="explore",
                                    discovery="outside"))
        else:
            regular.append(dict(story, topic=story["topics"][0], reason="edition"))

    chosen, publishers, topics = [], {}, {}

    def take(pool, limit, *, preserve_world=False):
        for _ in range(min(limit, len(pool), ISSUE_SIZE - len(chosen))):
            options = pool
            if preserve_world:
                options = [s for s in pool if "world" not in s["topics"]] or pool
            item = max(options, key=lambda s: (
                s["at"] / DAY - topics.get(s["topic"], 0) * 1.5
                - (3 if s["topic"] in less or (s["reason"] == "world"
                       and any(t in less for t in s["topics"])) else 0)
                - publishers.get(publisher(s), 0) * 1.15 + bool(s["summary"]) * 0.2,
                s["id"],
            ))
            pool.remove(item)
            chosen.append(item)
            name = publisher(item)
            publishers[name] = publishers.get(name, 0) + 1
            topics[item["topic"]] = topics.get(item["topic"], 0) + 1

    # The lead belongs to an explicit interest. World coverage has a separate
    # budget from discovery. A multi-topic event can occupy only one seat.
    worlds = [dict(s, topic="world", reason="world") for s in candidates
              if world_slots and "world" in s["topics"]]
    preserve = 0 < len(worlds) <= world_slots
    take(matches_keywords, 1, preserve_world=preserve)
    if world_slots and not chosen and following:
        take(regular, 1, preserve_world=preserve)
    if worlds:
        if chosen:
            worlds = [s for s in worlds if s["id"] != chosen[0]["id"]]
        adjacent = [s for s in adjacent if "world" not in s["topics"]]
        outside = [s for s in outside if "world" not in s["topics"]]
    discovered = min(EXPLORATION[prefs["explore"]], len(adjacent) + len(outside))
    if worlds:
        start = len(chosen)
        take(worlds, min(world_slots, ISSUE_SIZE - start - discovered))
        chosen[start:] = sorted(chosen[start:], key=lambda item: (-item["at"], item["id"]))
        reserved = {item["id"] for item in chosen[start:]}
        for pool in (matches_keywords, regular, repeat_interest, recent_work):
            pool[:] = [s for s in pool if s["id"] not in reserved]
    available = ISSUE_SIZE - discovered - len(chosen)
    contextual = [pool for pool in (recent_work, repeat_interest) if pool]
    if following and regular and not any(s["reason"] == "follow" for s in chosen):
        contextual = contextual[:max(0, available - 1)]
    contextual = contextual[:available]
    take(regular, available - len(contextual))
    for pool in contextual:
        take(pool, 1)
    regular_count = len(chosen)
    for slot in range(discovered):
        primary, alternate = (outside, adjacent) if slot == 1 else (adjacent, outside)
        take(primary or alternate, 1)
    exploration = chosen[regular_count:]
    if not following and focus:
        editorial = [dict(story, reason="edition") for story in adjacent + outside]
        take(editorial, ISSUE_SIZE - len(chosen))
        remaining = [dict(story, reason="edition") for story in recent_work + repeat_interest]
        take(remaining, ISSUE_SIZE - len(chosen))
    take(matches_keywords, ISSUE_SIZE - len(chosen))
    if worlds and len(chosen) < ISSUE_SIZE:
        used = {item["id"] for item in chosen}
        take([dict(s, reason="edition") for s in worlds if s["id"] not in used],
             ISSUE_SIZE - len(chosen))
    issue = chosen[:regular_count] + chosen[regular_count + len(exploration):]
    for position, story in zip((2, 4, 5), exploration):
        issue.insert(position, story)
    return issue


def import_text(payload):
    """Use the existing explicit conversation adapters; do not retain text."""
    text, source = payload.get("text", ""), payload.get("source", "text")
    if not isinstance(text, str) or not isinstance(source, str):
        raise Invalid("Invalid conversation format.")
    if source == "text":
        text = re.sub(r"(?s)```.*?(?:```|$)", " ", text)
    return suggest_topics(text, source)
