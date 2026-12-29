"""Pure story grouping and issue-selection functions.

The selector deliberately receives the feed catalogue instead of importing the
feed/IO module.  This keeps selection deterministic and prevents a circular
dependency when the public compatibility functions are exposed by ``news``.
"""

import re
import unicodedata

from .core import DAY

EXPLORATION = (0, 1, 2, 3)
ISSUE_SIZE = 6
WORLD_SLOTS = 2
HEADLINE_EQUIVALENTS = {
    "川普": "特朗普", "美國": "美国", "美对": "美国对", "發動": "发动",
    "攻擊": "打击", "攻击": "打击", "稱": "称", "宣佈": "宣布",
    "特朗普称": "特朗普", "發現": "发现",
    "臺灣": "台湾", "台灣": "台湾", "國會": "国会", "總統": "总统", "對": "对",
}
TOPIC_NEIGHBORS = {
    "world": ("economy", "society"),
    "economy": ("world", "technology", "society"),
    "technology": ("science", "economy"),
    "science": ("technology", "climate"),
    "climate": ("science", "society"),
    "culture": ("society",),
    "society": ("world", "economy", "climate", "culture"),
}


def comparable_title(title):
    text = unicodedata.normalize("NFKC", title).lower()
    for original, equivalent in HEADLINE_EQUIVALENTS.items():
        text = text.replace(original, equivalent)
    return re.sub(r"[^\w]", "", text)


def title_pairs(text):
    return {text[i:i + 2] for i in range(len(text) - 1)}


def publisher(story, feeds=None):
    """Return a stable publisher name without requiring the feed module."""
    if feeds is None:
        return story["source"]
    metadata = feeds.get(story["source"])
    return metadata[0].split(" · ", 1)[0] if metadata else story["source"]


def group_stories(stories, *, feeds=None):
    groups = []
    seen = set()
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
                if publisher(primary, feeds) != publisher(story, feeds) and len(coverage) < 2:
                    coverage.append({k: story[k] for k in ("url", "source", "title")})
                break
        else:
            groups.append((story, title, signature, pair_count, []))
    return [dict(story, coverage=coverage) for story, _, _, _, coverage in groups]


def select_issue(stories, prefs, hidden, now, *, context=None, less=(), previously_read=(),
                 world_slots=0, feeds=None, affinity=None, followups=None):
    following, mute = set(prefs["topics"]), set(prefs["muted"])
    context = context or {}
    affinity = {
        topic: max(-2, min(2, value))
        for topic, value in (affinity or {}).items()
        if isinstance(value, (int, float))
    }
    followups = followups or {}
    recurring = set(context.get("recurring", ())) - mute
    projects = {topic: label for topic, label in context.get("recent", {}).items() if topic not in mute}
    affinity_focus = [topic for topic, value in sorted(affinity.items()) if value > 0 and topic not in mute]
    focus = list(dict.fromkeys([*prefs["topics"], *sorted(recurring), *projects, *affinity_focus]))
    keywords = []
    for term in prefs.get("keywords", ()):
        pattern = re.escape(term)
        if term.isascii():
            pattern = r"(?<![a-zA-Z0-9])" + pattern + r"(?![a-zA-Z0-9])"
        keywords.append((term, re.compile(pattern, re.IGNORECASE)))
    candidates = group_stories(sorted(
        (dict(story, followup=followups[story["id"]])
         if story["id"] in followups else story
         for story in stories
         if -300 <= now - story["at"] <= 7 * DAY and not mute.intersection(story["topics"])
         and story["id"] not in hidden and story["id"] not in previously_read),
        key=lambda s: (-s["at"], s["id"]),
    ), feeds=feeds)
    if not focus:
        # A keyword-only edition can still discover around a matched story.
        # Do not infer a focus from an unmatched keyword: ordinary feed items
        # must remain ordinary edition material in that case.
        keyword_topics = [
            topic for story in candidates
            if any(pattern.search(story["title"]) or pattern.search(story["summary"])
                   for _, pattern in keywords)
            for topic in story["topics"]
        ]
        focus = list(dict.fromkeys(keyword_topics))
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
        elif any(topic in affinity_focus for topic in story["topics"]):
            topic = max((topic for topic in story["topics"] if topic in affinity_focus),
                        key=lambda candidate: affinity[candidate])
            regular.append(dict(story, topic=topic, reason="reading"))
        elif focus:
            bridge = next(
                ((followed, topic) for followed in focus for topic in story["topics"]
                 if topic in TOPIC_NEIGHBORS.get(followed, ())), None,
            )
            if bridge:
                followed, topic = bridge
                adjacent.append(dict(story, topic=topic, reason="explore",
                                     discovery="adjacent", via=followed))
            else:
                outside.append(dict(story, topic=story["topics"][0], reason="explore",
                                    discovery="outside"))
        else:
            # Keyword-only preferences do not turn the rest of the feed into
            # exploration; those stories remain ordinary edition material.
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
                + affinity.get(s["topic"], 0) * (
                    0 if s["reason"] in {"keyword", "follow", "world"} else 2.0
                )
                + (2.5 if s.get("followup") and s["reason"] not in {"world", "explore"} else 0)
                - publishers.get(publisher(s, feeds), 0) * 1.15 + bool(s["summary"]) * 0.2,
                s["id"],
            ))
            pool.remove(item)
            chosen.append(item)
            name = publisher(item, feeds)
            publishers[name] = publishers.get(name, 0) + 1
            topics[item["topic"]] = topics.get(item["topic"], 0) + 1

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
    cold_start = bool(world_slots and not focus and not keywords)
    if cold_start:
        regular = [item for item in regular if "world" not in item["topics"]]
    discovery_supply = len(regular) if cold_start else len(adjacent) + len(outside)
    discovered = min(EXPLORATION[prefs["explore"]], discovery_supply)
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
    regular_limit = available - len(contextual)
    if cold_start:
        regular_limit = min(regular_limit, len(regular) - discovered)
    take(regular, regular_limit)
    for pool in contextual:
        take(pool, 1)
    regular_count = len(chosen)
    for slot in range(discovered):
        if cold_start:
            take([dict(item, reason="explore", discovery="variety") for item in regular], 1)
            regular = [item for item in regular if item["id"] != chosen[-1]["id"]]
            continue
        # Light prefers adjacent. Higher levels add a cross-circle item when
        # one exists, while still falling back gracefully when it does not.
        primary, alternate = (outside, adjacent) if slot == 1 else (adjacent, outside)
        take(primary or alternate, 1)
    exploration = chosen[regular_count:]
    # Fill vacancies from general coverage while preserving the explicit discovery budget.
    can_fill = world_slots and prefs["explore"] and len(candidates) >= ISSUE_SIZE
    if focus and (not following or can_fill) and len(chosen) < ISSUE_SIZE:
        editorial = [
            dict((key, value) for key, value in story.items()
                 if key not in {"discovery", "via"})
            for story in adjacent + outside
        ]
        for story in editorial:
            story["reason"] = "edition"
        take(editorial, ISSUE_SIZE - len(chosen))
        remaining = [dict(story, reason="edition") for story in recent_work + repeat_interest]
        take(remaining, ISSUE_SIZE - len(chosen))
    take(matches_keywords, ISSUE_SIZE - len(chosen))
    if worlds and len(chosen) < ISSUE_SIZE:
        used = {item["id"] for item in chosen}
        remaining_worlds = [dict(s, reason="edition") for s in worlds if s["id"] not in used]
        take(remaining_worlds, ISSUE_SIZE - len(chosen))
    issue = chosen[:regular_count] + chosen[regular_count + len(exploration):]
    for position, story in zip((2, 4, 5), exploration):
        issue.insert(position, story)
    return issue
