"""Pure story grouping and issue-selection functions.

The selector deliberately receives the feed catalogue instead of importing the
feed/IO module.  This keeps selection deterministic and prevents a circular
dependency when the public compatibility functions are exposed by ``news``.

``select_issue`` is the legacy broad-profile selector.  ``plan_issue`` is the
opt-in vNext planner: it adds explicit roles, bounded exact world matching,
supply-aware duplicate filtering, opt-in general fill and a strictly verified
single project-evidence substitution.
"""

import itertools
import math
import re
import unicodedata
from collections import Counter
from urllib.parse import urlsplit

from .core import DAY

EXPLORATION = (0, 1, 2, 3)
ISSUE_SIZE = 6
WORLD_SLOTS = 2
ROLES = ("world", "focus", "explore", "regular")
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

# Conservative change markers used only to prevent unrelated headlines from
# collapsing into one event group.  Variants map to the same canonical stem.
_CHANGE_WORDS = {
    "open": "open", "opens": "open", "opened": "open", "opening": "open",
    "reopen": "reopen", "reopens": "reopen", "reopened": "reopen", "reopening": "reopen",
    "close": "close", "closes": "close", "closed": "close", "closing": "close",
    "closure": "close", "shut": "close", "shuts": "close", "shutdown": "close",
    "suspend": "suspend", "suspends": "suspend", "suspended": "suspend",
    "resume": "resume", "resumes": "resume", "resumed": "resume", "resuming": "resume",
    "approve": "approve", "approves": "approve", "approved": "approve",
    "reject": "reject", "rejects": "reject", "rejected": "reject",
    "ban": "ban", "bans": "ban", "banned": "ban",
    "lift": "lift", "lifts": "lift", "lifted": "lift",
    "block": "block", "blocks": "block", "blocked": "block",
    "allow": "allow", "allows": "allow", "allowed": "allow",
    "deny": "deny", "denies": "deny", "denied": "deny",
    "sign": "sign", "signs": "sign", "signed": "sign",
    "veto": "veto", "vetoes": "veto", "vetoed": "veto",
    "win": "win", "wins": "win", "won": "win",
    "lose": "lose", "loses": "lose", "lost": "lose",
    "rise": "rise", "rises": "rise", "rose": "rise", "rising": "rise",
    "fall": "fall", "falls": "fall", "fell": "fall", "falling": "fall",
    "gain": "gain", "gains": "gain", "gained": "gain",
    "drop": "drop", "drops": "drop", "dropped": "drop",
    "jump": "jump", "jumps": "jump", "jumped": "jump",
    "plunge": "plunge", "plunges": "plunge", "plunged": "plunge",
    "surge": "surge", "surges": "surge", "surged": "surge",
    "increase": "increase", "increases": "increase", "increased": "increase",
    "decrease": "decrease", "decreases": "decrease", "decreased": "decrease",
    "cut": "cut", "cuts": "cut",
    "expand": "expand", "expands": "expand", "expanded": "expand",
    "shrink": "shrink", "shrinks": "shrink", "shrank": "shrink",
    "launch": "launch", "launches": "launch", "launched": "launch",
    "cancel": "cancel", "cancels": "cancel", "cancelled": "cancel", "canceled": "cancel",
    "delay": "delay", "delays": "delay", "delayed": "delay",
    "postpone": "postpone", "postpones": "postpone", "postponed": "postpone",
    "arrest": "arrest", "arrests": "arrest", "arrested": "arrest",
    "release": "release", "releases": "release", "released": "release",
    "convict": "convict", "convicts": "convict", "convicted": "convict",
    "acquit": "acquit", "acquits": "acquit", "acquitted": "acquit",
    "resign": "resign", "resigns": "resign", "resigned": "resign",
    "appoint": "appoint", "appoints": "appoint", "appointed": "appoint",
    "fire": "fire", "fires": "fire", "fired": "fire",
    "hire": "hire", "hires": "hire", "hired": "hire",
    "elect": "elect", "elects": "elect", "elected": "elect",
    "survive": "survive", "survives": "survive", "survived": "survive",
    "die": "die", "dies": "die", "died": "die",
    "kill": "kill", "kills": "kill", "killed": "kill",
    "injure": "injure", "injures": "injure", "injured": "injure",
    "rescue": "rescue", "rescues": "rescue", "rescued": "rescue",
    "begin": "begin", "begins": "begin", "began": "begin",
    "end": "end", "ends": "end", "ended": "end",
    "finish": "finish", "finishes": "finish", "finished": "finish",
    "start": "start", "starts": "start", "started": "start",
    "halt": "halt", "halts": "halt", "halted": "halt",
    "leave": "leave", "leaves": "leave", "left": "leave",
    "enter": "enter", "enters": "enter", "entered": "enter",
    "return": "return", "returns": "return", "returned": "return",
    "profit": "profit", "profits": "profit",
    "loss": "loss", "losses": "loss",
    "打击": "打击", "攻击": "打击", "发动": "发起",
    "恢复": "恢复", "暂停": "暂停", "关闭": "关闭", "开放": "开放",
    "重开": "重开", "批准": "批准", "拒绝": "拒绝", "签署": "签署",
    "上涨": "上涨", "下跌": "下跌", "通过": "通过", "否决": "否决",
}
_SUMMARY_STOP = {
    "about", "after", "also", "amid", "analysis", "and", "announcement", "around",
    "before", "being", "between", "breaking", "brief", "could", "event", "from",
    "has", "have", "into", "latest", "more", "news", "report", "says", "story",
    "summary", "than", "that", "the", "their", "this", "today", "update", "what",
    "when", "with", "will", "would",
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


def _story_sort_key(story):
    return (
        -story["at"],
        str(story.get("id", "")),
        str(story.get("title", "")),
        str(story.get("source", "")),
        str(story.get("url", "")),
    )


_ANCHOR_RES = tuple(re.compile(pattern) for pattern in (
    r"\b(?:in|near|at|from) ([A-Z][a-z]+(?: [A-Z][a-z]+){0,2})\b",
    r"\b(?:route|line|flight|train) [A-Za-z]*([0-9]+)\b",
    r"([0-9]+)号线",
))
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)*")
_ENTITY_RE = re.compile(r"\b[A-Z][a-z]+\b")
_ASCII_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{2,}")
_CJK_RUN_RE = re.compile(r"[\u3400-\u9fff]{2,}")
_ALPHA_RE = re.compile(r"[a-z]+")
_NONWORD_RE = re.compile(r"[^\w]")


def _normalized_words(text):
    text = unicodedata.normalize("NFKC", text or "")
    result = set()
    for word in _ASCII_WORD_RE.findall(text):
        lowered = word.lower()
        if lowered not in _SUMMARY_STOP:
            result.add(lowered)
    for run in _CJK_RUN_RE.findall(text):
        result.update(run[index:index + 2] for index in range(len(run) - 1))
    return result


class _StoryProfile:
    """Reusable per-story text evidence used for exact pair comparisons."""

    __slots__ = (
        "ct", "pairs", "pair_count", "pair_mask", "grams", "anchors", "numbers",
        "entities", "changes", "summary_key", "summary_topics", "url",
    )

    def __init__(self, story):
        title = story.get("title", "") if isinstance(story, dict) else ""
        if not isinstance(title, str):
            title = ""
        normalized = unicodedata.normalize("NFKC", title)
        mapped = normalized.lower()
        for original, equivalent in HEADLINE_EQUIVALENTS.items():
            mapped = mapped.replace(original, equivalent)
        ct = _NONWORD_RE.sub("", mapped)
        self.ct = ct
        pairs = frozenset(ct[index:index + 2] for index in range(len(ct) - 1))
        self.pairs = pairs
        self.pair_count = len(pairs)
        self.pair_mask = 0
        self.grams = (
            frozenset(ct[index:index + 12] for index in range(len(ct) - 11))
            if len(ct) >= 12 else frozenset()
        )
        self.anchors = tuple(frozenset(pattern.findall(title)) for pattern in _ANCHOR_RES)
        self.numbers = frozenset(_NUMBER_RE.findall(normalized))
        self.entities = frozenset(
            match.group(0).lower()
            for match in _ENTITY_RE.finditer(normalized)
            if match.start() > 0
        )
        tokens = _ALPHA_RE.findall(mapped)
        for run in _CJK_RUN_RE.findall(mapped):
            tokens.extend(run[index:index + 2] for index in range(len(run) - 1))
        self.changes = frozenset(
            _CHANGE_WORDS[token] for token in tokens if token in _CHANGE_WORDS
        )
        summary = story.get("summary", "") if isinstance(story, dict) else ""
        self.summary_key = None
        self.summary_topics = frozenset()
        if isinstance(summary, str):
            normalized_summary = " ".join(
                unicodedata.normalize("NFKC", summary).lower().split()
            )
            if len(normalized_summary) >= 24:
                tokens = _normalized_words(normalized_summary)
                if len(tokens) >= 4:
                    self.summary_key = normalized_summary
                    raw_topics = story.get("topics") or ()
                    self.summary_topics = frozenset(
                        topic for topic in raw_topics if isinstance(topic, str)
                    )
        url = story.get("url") if isinstance(story, dict) else None
        self.url = url if isinstance(url, str) and url else ""


def _assign_pair_masks(profiles):
    index = {}
    for profile in profiles:
        for pair in profile.pairs:
            if pair not in index:
                index[pair] = len(index)
    if len(index) > 4096:
        for profile in profiles:
            profile.pair_mask = None
        return
    for profile in profiles:
        mask = 0
        for pair in profile.pairs:
            mask |= 1 << index[pair]
        profile.pair_mask = mask


def _profiles_conflict(left, right):
    for left_anchors, right_anchors in zip(left.anchors, right.anchors):
        if left_anchors and right_anchors and left_anchors.isdisjoint(right_anchors):
            return True
    if left.numbers and right.numbers and left.numbers != right.numbers:
        return True
    if left.entities and right.entities and left.entities.isdisjoint(right.entities):
        return True
    return left.changes != right.changes and (left.changes or right.changes)


def _profiles_related(left, right, *, include_url=False):
    if include_url and left.url and left.url == right.url:
        return True
    shorter, longer = left.ct, right.ct
    if len(shorter) > len(longer):
        shorter, longer = longer, shorter
    if len(shorter) >= 12 and shorter in longer:
        return not _profiles_conflict(left, right)
    if left.pair_count >= 7 and right.pair_count >= 7:
        if left.pair_mask is not None and right.pair_mask is not None:
            overlap = (left.pair_mask & right.pair_mask).bit_count()
        else:
            overlap = len(left.pairs & right.pairs)
        union = left.pair_count + right.pair_count - overlap
        if overlap >= 0.58 * union:
            return not _profiles_conflict(left, right)
    return (
        left.summary_key is not None and left.summary_key == right.summary_key
        and not (left.summary_topics and right.summary_topics
                 and left.summary_topics.isdisjoint(right.summary_topics))
        and not _profiles_conflict(left, right)
    )


class _TokenIndex:
    __slots__ = ("pair_masks", "grams", "prefixes", "summaries")

    def __init__(self):
        self.pair_masks = {}
        self.grams = {}
        self.prefixes = {}
        self.summaries = {}

    def add(self, profile, entry):
        if profile.pair_count >= 7:
            bit = 1 << entry
            for pair in profile.pairs:
                self.pair_masks[pair] = self.pair_masks.get(pair, 0) | bit
        for gram in profile.grams:
            self.grams.setdefault(gram, []).append(entry)
        if profile.grams:
            self.prefixes.setdefault(profile.ct[:12], []).append(entry)
        if profile.summary_key is not None:
            self.summaries.setdefault(profile.summary_key, []).append(entry)

    def _jaccard_mask(self, profile, all_mask):
        planes = []
        for pair in profile.pairs:
            carry = self.pair_masks.get(pair)
            if not carry:
                continue
            bit = 0
            while carry:
                if bit == len(planes):
                    planes.append(carry)
                    break
                overflow = planes[bit] & carry
                planes[bit] ^= carry
                carry = overflow
                bit += 1
        if not planes:
            return 0
        threshold = math.ceil(0.58 * profile.pair_count)
        highest = max(len(planes) - 1, threshold.bit_length() - 1)
        greater = 0
        equal = all_mask
        for bit in range(highest, -1, -1):
            plane = planes[bit] if bit < len(planes) else 0
            if (threshold >> bit) & 1:
                equal &= plane
            else:
                greater |= equal & plane
                equal &= ~plane
        return (greater | equal) & all_mask

    def collect(self, profile, found, all_mask):
        if not self.pair_masks and not self.grams and not self.summaries:
            return
        if profile.summary_key is not None:
            found.update(self.summaries.get(profile.summary_key, ()))
        # A contained title starts with a 12-character prefix inside the longer
        # title. Use the prefix in both directions, then test full containment.
        if profile.grams:
            found.update(self.grams.get(profile.ct[:12], ()))
        for gram in profile.grams:
            if gram in self.prefixes:
                found.update(self.prefixes[gram])
        if profile.pair_count < 7:
            return
        mask = self._jaccard_mask(profile, all_mask)
        while mask:
            bit = mask & -mask
            found.add(bit.bit_length() - 1)
            mask ^= bit


class _ChangesBlock:
    __slots__ = ("empty", "numbered")

    def __init__(self):
        self.empty = _TokenIndex()
        self.numbered = {}


class _RelatedIndex:
    __slots__ = ("profiles", "by_changes", "urls")

    def __init__(self):
        self.profiles = []
        self.by_changes = {}
        self.urls = {}

    def add(self, profile):
        entry = len(self.profiles)
        self.profiles.append(profile)
        block = self.by_changes.get(profile.changes)
        if block is None:
            block = _ChangesBlock()
            self.by_changes[profile.changes] = block
        if profile.numbers:
            numbered = block.numbered.get(profile.numbers)
            if numbered is None:
                numbered = _TokenIndex()
                block.numbered[profile.numbers] = numbered
            numbered.add(profile, entry)
        else:
            block.empty.add(profile, entry)
        if profile.url:
            self.urls.setdefault(profile.url, []).append(entry)
        return entry

    def candidates(self, profile, *, include_url=False):
        found = set()
        block = self.by_changes.get(profile.changes)
        if block is not None:
            if profile.numbers:
                indexes = (block.numbered.get(profile.numbers), block.empty)
            else:
                indexes = (block.empty, *block.numbered.values())
            all_mask = (1 << len(self.profiles)) - 1
            for index in indexes:
                if index is not None:
                    index.collect(profile, found, all_mask)
        if include_url and profile.url:
            found.update(self.urls.get(profile.url, ()))
        return found


def _index_has_related(index, profile, *, include_url=False):
    for entry in index.candidates(profile, include_url=include_url):
        if _profiles_related(index.profiles[entry], profile, include_url=include_url):
            return True
    return False


def _group_profiled(stories, feeds):
    valid = [
        story for story in stories
        if isinstance(story, dict) and isinstance(story.get("id"), str)
        and isinstance(story.get("at"), int) and isinstance(story.get("title"), str)
    ]
    ordered = sorted(valid, key=_story_sort_key)
    unique = []
    seen = set()
    for story in ordered:
        if story["id"] in seen:
            continue
        seen.add(story["id"])
        unique.append(story)
    profiles = [_StoryProfile(story) for story in unique]
    _assign_pair_masks(profiles)
    groups = []
    group_profiles = []
    index = _RelatedIndex()
    for story, profile in zip(unique, profiles):
        candidates = index.candidates(profile)
        matched = None
        for candidate in sorted(candidates):
            primary = groups[candidate][0]
            if abs(primary["at"] - story["at"]) > 2 * DAY:
                continue
            if _profiles_related(index.profiles[candidate], profile):
                matched = candidate
                break
        if matched is not None:
            primary, coverage = groups[matched]
            if publisher(primary, feeds) != publisher(story, feeds) and len(coverage) < 2:
                coverage.append({key: story[key] for key in ("url", "source", "title")})
        else:
            groups.append((story, []))
            group_profiles.append(profile)
            index.add(profile)
    return [dict(story, coverage=coverage) for story, coverage in groups], group_profiles


def group_stories(stories, *, feeds=None):
    """Group related reports deterministically, newest primary first.

    Input order no longer chooses a primary or reorders groups; the newest
    timestamp wins, with the story ID as a stable tie-break.  Existing explicit
    primary expectations (same story, newest timestamp) are preserved.
    """
    return _group_profiled(stories, feeds)[0]


def _compile_keywords(prefs):
    keywords = []
    seen = set()
    for term in prefs.get("keywords", ()):
        if not isinstance(term, str) or not term or term in seen:
            continue
        seen.add(term)
        pattern = re.escape(term)
        if term.isascii():
            pattern = r"(?<![a-zA-Z0-9])" + pattern + r"(?![a-zA-Z0-9])"
        keywords.append((term, re.compile(pattern, re.IGNORECASE)))
    return keywords


def _term_patterns(terms):
    compiled = []
    for term, weight in sorted((terms or {}).items()):
        if not isinstance(term, str) or not term.strip() or not weight:
            continue
        pattern = re.escape(term)
        if term.isascii():
            pattern = r"(?<![a-zA-Z0-9])" + pattern + r"(?![a-zA-Z0-9])"
        compiled.append((weight, re.compile(pattern, re.IGNORECASE)))
    return compiled


def _term_match(story, compiled_terms):
    if not compiled_terms:
        return 0.0
    text = f'{story.get("title", "")} {story.get("summary", "")}'
    total = 0.0
    for weight, pattern in compiled_terms:
        if pattern.search(text):
            total += weight
    return min(3.0, total)


def _ranking_score(item, *, topics, publishers, less, affinity, feeds,
                   term_affinity=None):
    """Shared score material for legacy selection and planning."""
    term_bonus = 1.4 * _term_match(item, term_affinity)
    return (
        item["at"] / DAY - topics.get(item["topic"], 0) * 1.5
        - (3 if item["topic"] in less or (item["reason"] == "world"
                and any(t in less for t in item["topics"])) else 0)
        + affinity.get(item["topic"], 0) * (
            0 if item["reason"] in {"keyword", "follow", "world"} else 2.0
        )
        + (2.5 if item.get("followup") and item["reason"] not in {"world", "explore"} else 0)
        - publishers.get(publisher(item, feeds), 0) * 1.15
        + bool(item.get("summary")) * 0.2
        + term_bonus
    )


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
    keywords = _compile_keywords(prefs)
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
                _ranking_score(s, topics=topics, publishers=publishers, less=less,
                               affinity=affinity, feeds=feeds),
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


# ---------------------------------------------------------------------------
# vNext planner
# ---------------------------------------------------------------------------

def _string_list(value):
    if not isinstance(value, (list, tuple, set)):
        return []
    result = []
    for item in value:
        if isinstance(item, str) and item.strip() and item not in result:
            result.append(item)
    return result


def _normalize_prefs(prefs):
    prefs = prefs if isinstance(prefs, dict) else {}
    explorer = prefs.get("explore", 0)
    if isinstance(explorer, bool) or not isinstance(explorer, int):
        explorer = 0
    explorer = max(EXPLORATION[0], min(EXPLORATION[-1], explorer))
    return {
        "topics": _string_list(prefs.get("topics", ())),
        "muted": set(_string_list(prefs.get("muted", ()))),
        "keywords": _string_list(prefs.get("keywords", ())),
        "explore": explorer,
        "generalFill": prefs.get("generalFill") is True,
    }


def _normalize_less(less, now):
    if isinstance(less, dict):
        result = set()
        for topic, until in less.items():
            if not isinstance(topic, str):
                continue
            if isinstance(until, (int, float)) and not isinstance(until, bool):
                if until > now:
                    result.add(topic)
            else:
                result.add(topic)
        return result
    return set(_string_list(less))


def _normalize_affinity(affinity):
    """Accept legacy flat topic scores or personalization {'topics','terms'}."""
    if not isinstance(affinity, dict):
        return {}, {}
    structured = "topics" in affinity or "terms" in affinity
    raw_topics = affinity.get("topics") if structured else affinity
    raw_terms = affinity.get("terms") if structured else {}
    topics = {}
    if isinstance(raw_topics, dict):
        for topic, value in raw_topics.items():
            if (isinstance(topic, str) and topic.strip()
                    and isinstance(value, (int, float)) and not isinstance(value, bool)
                    and math.isfinite(value) and value):
                topics[topic] = max(-2.0, min(2.0, float(value)))
    terms = {}
    if isinstance(raw_terms, dict):
        for term, value in raw_terms.items():
            if (isinstance(term, str) and term.strip()
                    and isinstance(value, (int, float)) and not isinstance(value, bool)
                    and math.isfinite(value) and value):
                terms[term.strip().lower()] = max(-2.0, min(2.0, float(value)))
    return topics, terms


def _normalize_project_matches(project_matches):
    if not isinstance(project_matches, dict):
        return {}
    result = {}
    for story_id, evidence in project_matches.items():
        if not isinstance(story_id, str) or not isinstance(evidence, dict):
            continue
        label = evidence.get("label")
        label = label.strip() if isinstance(label, str) else ""
        project_id = evidence.get("projectId")
        project_id = project_id.strip() if isinstance(project_id, str) else ""
        term = evidence.get("term")
        term = term.strip() if isinstance(term, str) else ""
        weight = evidence.get("weight")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            continue
        if not math.isfinite(weight):
            continue
        weight = max(0.0, min(1.0, float(weight)))
        if not label and not project_id:
            continue
        result[story_id] = {
            "label": label or project_id,
            "projectId": project_id,
            "term": term[:120],
            "weight": weight,
        }
    return result


def _window_stories(stories, now):
    """Return deterministic de-duplicated public copies inside the window."""
    if stories is None or isinstance(stories, (str, bytes, dict)):
        return []
    try:
        rows = list(stories)
    except TypeError:
        return []
    valid = []
    for story in rows:
        if not isinstance(story, dict):
            continue
        ident = story.get("id")
        at = story.get("at")
        title = story.get("title")
        if (not isinstance(ident, str) or not isinstance(title, str)
                or isinstance(at, bool) or not isinstance(at, int)):
            continue
        url = story.get("url")
        if (not isinstance(url, str) or not isinstance(story.get("summary"), str)
                or story.get("kind") not in {"article", "video"}):
            continue
        try:
            address = urlsplit(url)
            if (address.scheme not in {"http", "https"} or not address.hostname
                    or address.username is not None or address.password is not None):
                continue
        except ValueError:
            continue
        topics = story.get("topics")
        if not isinstance(topics, (list, tuple)):
            topics = []
        topics = [topic for topic in topics if isinstance(topic, str) and topic.strip()]
        copy = dict(story, topics=topics, title=title,
                    summary=story.get("summary") if isinstance(story.get("summary"), str) else "")
        if not (-300 <= now - at <= 7 * DAY):
            continue
        valid.append(copy)
    ordered = sorted(valid, key=_story_sort_key)
    seen = set()
    result = []
    for story in ordered:
        if story["id"] in seen:
            continue
        seen.add(story["id"])
        result.append(story)
    return result


def _attach_followups(groups, eligible, followups):
    if not followups:
        return
    signatures = {}
    for story in eligible:
        if story["id"] in followups:
            signatures.setdefault(
                (story.get("url"), story.get("source"), story.get("title")),
                followups[story["id"]],
            )
    for group in groups:
        if group["id"] in followups:
            group["followup"] = followups[group["id"]]
            continue
        for coverage in group.get("coverage", ()):
            followup = signatures.get((
                coverage.get("url"), coverage.get("source"), coverage.get("title"),
            ))
            if followup is not None:
                group["followup"] = followup
                break


def _select_one(pool, *, counts, publishers, less, affinity, feeds,
                term_affinity):
    if not pool:
        return None
    return max(pool, key=lambda item: (
        _ranking_score(item, topics=counts, publishers=publishers, less=less,
                       affinity=affinity, feeds=feeds, term_affinity=term_affinity),
        item["id"],
    ))


def _take_plan(pool, limit, *, counts, publishers, less, affinity, feeds,
               term_affinity):
    items = list(pool)
    picked = []
    for _ in range(min(limit, len(items))):
        item = _select_one(items, counts=counts, publishers=publishers, less=less,
                           affinity=affinity, feeds=feeds, term_affinity=term_affinity)
        if item is None:
            break
        items.remove(item)
        picked.append(item)
        name = publisher(item, feeds)
        publishers[name] = publishers.get(name, 0) + 1
        counts[item["topic"]] = counts.get(item["topic"], 0) + 1
    return picked


def _match_world(pool, slots, *, counts, publishers, less, affinity, feeds,
                 term_affinity, dual_limit=None):
    """Exact small maximum-weight matching for up to two world seats.

    Distinct publisher brands are required when a feasible matching exists;
    otherwise the fallback still fills available seats with distinct articles.
    A dual-role limit leaves at least one focus story available when possible.
    """
    if not slots or not pool:
        return []
    items = sorted(pool, key=lambda item: item["id"])
    scores = {
        item["id"]: _ranking_score(
            item, topics=counts, publishers=publishers, less=less,
            affinity=affinity, feeds=feeds, term_affinity=term_affinity,
        )
        for item in items
    }
    remaining_capacity = min(slots, len(items))

    def rank_key(item):
        return (-round(scores[item["id"]], 12), item["id"])

    # With at most two seats, only the strongest few items per role flag can
    # participate in an optimal feasible pair. Keep a handful so publisher and
    # dual-role constraints remain exact without enumerating every pair.
    reduced = {}
    for dual in (False, True):
        matching = [item for item in items if bool(item.get("_dual")) == dual]
        for item in sorted(matching, key=rank_key)[:3]:
            reduced[item["id"]] = item
        by_publisher = {}
        for item in matching:
            name = publisher(item, feeds)
            current = by_publisher.get(name)
            if current is None or rank_key(item) < rank_key(current):
                by_publisher[name] = item
        for item in sorted(by_publisher.values(), key=rank_key)[:3]:
            reduced[item["id"]] = item
    candidates = sorted(reduced.values(), key=lambda item: item["id"])
    for size in range(remaining_capacity, 0, -1):
        for distinct in (True, False):
            feasible = []
            for combo in itertools.combinations(candidates, size):
                if dual_limit is not None:
                    dual = sum(1 for item in combo if item.get("_dual"))
                    if dual > dual_limit:
                        continue
                if distinct and len({publisher(item, feeds) for item in combo}) != size:
                    continue
                total = sum(scores[item["id"]] for item in combo)
                feasible.append((total, combo))
            if feasible:
                total, combo = min(
                    feasible,
                    key=lambda row: (-round(row[0], 12),
                                     tuple(sorted(item["id"] for item in row[1]))),
                )
                return sorted(combo, key=lambda item: (-item["at"], item["id"]))
    return []


def _choose_explore(adjacent, outside, cold_pool, level, has_focus, keywords, *,
                    counts, publishers, less, affinity, feeds, term_affinity):
    picked = []
    if level <= 0:
        return picked
    if has_focus:
        adjacent = list(adjacent)
        outside = list(outside)
        for slot in range(level):
            if not adjacent and not outside:
                break
            if slot == 1:
                pool = outside if outside else adjacent
            else:
                pool = adjacent if adjacent else outside
            item = _select_one(pool, counts=counts, publishers=publishers, less=less,
                               affinity=affinity, feeds=feeds,
                               term_affinity=term_affinity)
            if item is None:
                break
            if item in adjacent:
                adjacent.remove(item)
            if item in outside:
                outside.remove(item)
            item["reason"] = "explore"
            item["role"] = "explore"
            picked.append(item)
            name = publisher(item, feeds)
            publishers[name] = publishers.get(name, 0) + 1
            counts[item["topic"]] = counts.get(item["topic"], 0) + 1
        return picked
    if keywords:
        return picked
    cold = list(cold_pool)
    for _ in range(min(level, len(cold))):
        item = _select_one(cold, counts=counts, publishers=publishers, less=less,
                           affinity=affinity, feeds=feeds, term_affinity=term_affinity)
        if item is None:
            break
        cold.remove(item)
        item["reason"] = "explore"
        item["role"] = "explore"
        item["discovery"] = "variety"
        item.pop("via", None)
        picked.append(item)
        name = publisher(item, feeds)
        publishers[name] = publishers.get(name, 0) + 1
        counts[item["topic"]] = counts.get(item["topic"], 0) + 1
    return picked


def _public_item(item, *, role, reason, topic=None):
    result = {key: value for key, value in item.items() if not key.startswith("_")}
    result.pop("discovery", None)
    result.pop("via", None)
    result["role"] = role
    result["reason"] = reason
    if topic is not None:
        result["topic"] = topic
    elif "topic" not in result:
        result["topic"] = item["topics"][0] if item.get("topics") else ""
    return result


def _attach_project(item, evidence):
    if evidence["weight"] <= 0:
        return
    item["projectMatch"] = {key: evidence[key] for key in ("label", "projectId", "term")}
    # Existing localhost readers use project and projectTerm.
    item["project"] = evidence["label"]
    item["projectTerm"] = evidence["term"]
    item["projectWeight"] = evidence["weight"]


def _is_protected(item, fixed_ids):
    if item.get("role") in {"world", "explore"}:
        return True
    if item.get("reason") in {"follow", "keyword"}:
        return True
    if item.get("followup"):
        return True
    if item.get("id") in fixed_ids:
        return True
    if any(item.get(key) for key in ("fixed", "manual", "pinned", "locked")):
        return True
    return False


def plan_issue(stories, prefs, hidden, now, *, context=None, less=(), previously_read=(),
               world_slots=2, feeds=None, affinity=None, followups=None,
               project_matches=None, repeated=()):
    """Plan an opt-in vNext issue.

    ``repeated`` is a set of already-visible article IDs: those IDs are treated
    as strict duplicates (never selected), and their in-window records are also
    used as supplied evidence to suppress old same-event/probable duplicates.
    """
    preferences = _normalize_prefs(prefs)
    following = preferences["topics"]
    muted = preferences["muted"]
    explicit_topics = [topic for topic in following if topic not in muted]
    keywords = _compile_keywords(preferences)
    explore_level = preferences["explore"]
    general_fill = preferences["generalFill"]

    if isinstance(world_slots, bool) or not isinstance(world_slots, int):
        world_slots = WORLD_SLOTS
    world_slots = max(0, min(WORLD_SLOTS, world_slots))

    hidden_ids = set(hidden or ())
    read_ids = set(previously_read or ())
    repeated_ids = set(repeated or ())
    less_topics = _normalize_less(less, now)
    topic_affinity, term_affinity = _normalize_affinity(affinity)
    affinity_focus = sorted(
        topic for topic, value in topic_affinity.items()
        if value > 0 and topic not in muted
    )
    positive_terms = {term: value for term, value in term_affinity.items() if value > 0}
    compiled_terms = _term_patterns(positive_terms)
    followups = followups if isinstance(followups, dict) else {}
    matches = _normalize_project_matches(project_matches)

    all_stories = _window_stories(stories, now)
    if feeds is None:
        brands = {}
        for story in all_stories:
            source = story.get("source")
            if not isinstance(source, str):
                continue
            if source == "bbc" or source.startswith("bbc-"):
                brands[source] = ("BBC News", "", "", "")
            elif source.startswith("guardian-"):
                brands[source] = ("The Guardian", "", "", "")
            else:
                brands.setdefault(source, (source, "", "", ""))
        feeds = brands

    context = context if isinstance(context, dict) else {}
    recurring = set(_string_list(context.get("recurring", ()))) - muted
    raw_projects = context.get("recent", {})
    projects = {
        topic: label for topic, label in sorted(raw_projects.items())
        if isinstance(topic, str) and isinstance(label, str) and topic not in muted
    } if isinstance(raw_projects, dict) else {}

    fixed_ids = set()
    if isinstance(prefs, dict):
        for key in ("fixed", "fixedIds", "manualOrder"):
            value = prefs.get(key)
            if isinstance(value, (list, tuple, set)):
                fixed_ids.update(_string_list(value))

    focus = list(dict.fromkeys([
        *explicit_topics,
        *sorted(recurring),
        *sorted(projects),
        *affinity_focus,
    ]))

    excluded = []
    eligible = []
    for story in all_stories:
        if (muted.intersection(story["topics"]) or story["id"] in hidden_ids
                or story["id"] in read_ids or story["id"] in repeated_ids):
            excluded.append(story)
        else:
            eligible.append(story)

    excluded_groups, excluded_profiles = (
        _group_profiled(excluded, feeds) if excluded else ([], [])
    )
    groups, group_profiles = _group_profiled(eligible, feeds)
    if excluded_profiles and group_profiles:
        _assign_pair_masks([*excluded_profiles, *group_profiles])
    # Suppress probable duplicates of hidden/read/repeated/muted events.
    excluded_index = _RelatedIndex()
    for profile in excluded_profiles:
        excluded_index.add(profile)
    clean_groups = []
    clean_profiles = []
    for group, profile in zip(groups, group_profiles):
        if excluded_index.profiles and _index_has_related(
                excluded_index, profile, include_url=True):
            continue
        clean_groups.append(group)
        clean_profiles.append(profile)
    # Collapse older probable duplicates that fall outside the two-day window.
    kept = []
    kept_index = _RelatedIndex()
    for group, profile in zip(clean_groups, clean_profiles):
        if _index_has_related(kept_index, profile, include_url=True):
            continue
        kept.append(group)
        kept_index.add(profile)
    groups = kept
    _attach_followups(groups, eligible, followups)

    if not groups:
        return []

    if not focus:
        keyword_topics = []
        reading_topics = []
        for story in groups:
            matched = any(pattern.search(story["title"]) or pattern.search(story["summary"])
                          for _, pattern in keywords)
            if matched:
                keyword_topics.extend(story["topics"])
            elif _term_match(story, compiled_terms) > 0:
                reading_topics.extend(story["topics"])
        focus = list(dict.fromkeys([*keyword_topics, *reading_topics]))

    has_focus = bool(focus)
    categories = {name: [] for name in (
        "keyword", "followup", "follow", "reading", "recurring", "project",
        "unclassified",
    )}
    world_candidates = []

    for group in groups:
        story = dict(group)
        keyword = next((term for term, pattern in keywords
                        if pattern.search(story["title"]) or pattern.search(story["summary"])), None)
        follows = [topic for topic in explicit_topics if topic in story["topics"]]
        recurring_topic = next((topic for topic in story["topics"] if topic in recurring), None)
        project_topic = next((topic for topic in story["topics"] if topic in projects), None)
        affinity_topic = next(
            (topic for topic in sorted(
                (topic for topic in story["topics"] if topic in affinity_focus),
                key=lambda topic: (-topic_affinity[topic], topic),
            )), None
        )
        term_score = _term_match(story, compiled_terms)

        item = None
        if keyword:
            item = dict(story, topic=(follows or story["topics"] or [""])[0],
                        reason="keyword", keyword=keyword, role="focus")
            categories["keyword"].append(item)
        elif follows:
            topic = follows[0]
            item = dict(story, topic=topic, reason="follow", role="focus")
            if topic in projects:
                item["project"] = projects[topic]
            categories["follow"].append(item)
        elif story["id"] in followups:
            item = dict(story, topic=(story["topics"] or [""])[0],
                        reason="follow", role="focus")
            categories["followup"].append(item)
        elif recurring_topic:
            item = dict(story, topic=recurring_topic, reason="recurring", role="focus")
            categories["recurring"].append(item)
        elif project_topic:
            item = dict(story, topic=project_topic, reason="project", role="focus",
                        project=projects[project_topic])
            categories["project"].append(item)
        elif affinity_topic or term_score > 0:
            match_topic = affinity_topic
            if match_topic is None:
                # A positive term is anchored to the story's own first topic.
                topic_counts = {topic: story["topics"].count(topic) for topic in story["topics"]}
                anchor = max(topic_counts, key=lambda topic: topic_counts[topic]) if topic_counts else ""
                for topic in focus:
                    if topic in story["topics"]:
                        anchor = topic
                        break
                match_topic = anchor
            item = dict(story, topic=match_topic or (story["topics"] or [""])[0],
                        reason="reading", role="focus")
            categories["reading"].append(item)

        if item is not None:
            if (world_slots and "world" in story["topics"]
                    and not story.get("followup")):
                world_candidates.append(
                    dict(story, topic="world", reason="world", role="world", _dual=True)
                )
            continue
        if world_slots and "world" in story["topics"]:
            world_candidates.append(
                dict(story, topic="world", reason="world", role="world")
            )
        else:
            categories["unclassified"].append(dict(
                story, topic=(story["topics"] or [""])[0],
                reason="edition", role="regular",
            ))

    counts, publishers = {}, {}
    focus_total = sum(len(categories[name]) for name in (
        "keyword", "followup", "follow", "reading", "recurring", "project",
    ))
    worlds = _match_world(
        world_candidates, world_slots, counts=counts, publishers=publishers,
        less=less_topics, affinity=topic_affinity, feeds=feeds,
        term_affinity=compiled_terms, dual_limit=max(0, focus_total - 1),
    )
    chosen_world = list(worlds)
    for item in chosen_world:
        name = publisher(item, feeds)
        publishers[name] = publishers.get(name, 0) + 1
        counts[item["topic"]] = counts.get(item["topic"], 0) + 1

    adjacent, outside = [], []
    if has_focus:
        remaining_unclassified = categories["unclassified"]
        for item in remaining_unclassified:
            bridge = None
            for followed in focus:
                for topic in item["topics"]:
                    if topic in TOPIC_NEIGHBORS.get(followed, ()):
                        bridge = (followed, topic)
                        break
                if bridge:
                    break
            if bridge:
                followed, topic = bridge
                adjacent.append(dict(item, topic=topic, reason="explore",
                                     discovery="adjacent", via=followed))
            else:
                outside.append(dict(item, topic=(item["topics"] or [""])[0],
                                    reason="explore", discovery="outside"))
        # Story classification edition defaults are replaced for exploration.
        categories["unclassified"] = []
    cold_pool = [item for item in categories["unclassified"]
                 if "world" not in item["topics"]] if not has_focus else []

    explore_picks = _choose_explore(
        adjacent, outside, cold_pool, explore_level, has_focus, keywords,
        counts=counts, publishers=publishers, less=less_topics,
        affinity=topic_affinity, feeds=feeds, term_affinity=compiled_terms,
    )
    selected_ids = {item["id"] for item in chosen_world + explore_picks}
    capacity = max(0, ISSUE_SIZE - len(chosen_world) - len(explore_picks))
    focus_selected = []

    tiers = (
        (categories["keyword"], "keyword"),
        (categories["followup"], "follow"),
        (categories["follow"], "follow"),
        (categories["reading"], "reading"),
        (categories["recurring"], "recurring"),
        (categories["project"], "project"),
    )
    for pool, reason in tiers:
        if capacity <= 0:
            break
        available_pool = [item for item in pool if item["id"] not in selected_ids]
        picked = _take_plan(
            available_pool, capacity, counts=counts, publishers=publishers,
            less=less_topics, affinity=topic_affinity, feeds=feeds,
            term_affinity=compiled_terms,
        )
        for item in picked:
            item["role"] = "focus"
            item["reason"] = reason
            selected_ids.add(item["id"])
            focus_selected.append(item)
            capacity -= 1

    strict_off = explore_level == 0 and bool(explicit_topics) and not general_fill
    if capacity > 0:
        ordinary = [
            dict(group, topic=(group["topics"] or [""])[0], reason="edition", role="regular")
            for group in groups
            if group["id"] not in selected_ids and (not strict_off or "world" in group["topics"])
        ]
        focus_selected.extend(_take_plan(
            ordinary, capacity, counts=counts, publishers=publishers,
            less=less_topics, affinity=topic_affinity, feeds=feeds, term_affinity=compiled_terms,
        ))

    # Strip exploration-only keys from non-explore stories.
    for item in focus_selected:
        item.pop("discovery", None)
        item.pop("via", None)

    # Assemble a stable issue layout: focus lead, world seats, remaining focus,
    # then discovery seats at the same reserved positions used by the legacy
    # layout when present.
    if focus_selected and chosen_world:
        ordered = [focus_selected[0], *chosen_world, *focus_selected[1:]]
    else:
        ordered = [*focus_selected, *chosen_world]
    ordered = [_public_item(item, role=item["role"], reason=item["reason"],
                            topic=item["topic"]) for item in ordered]
    for position, item in zip((2, 4, 5), explore_picks):
        presented = _public_item(item, role="explore", reason="explore",
                                 topic=item["topic"])
        if "discovery" in item:
            presented["discovery"] = item["discovery"]
        if item.get("via") is not None:
            presented["via"] = item["via"]
        ordered.insert(min(position, len(ordered)), presented)

    # Apply project evidence only after the no-project baseline exists.
    for item in ordered:
        evidence = matches.get(item["id"])
        if evidence and evidence["weight"] > 0:
            _attach_project(item, evidence)

    if not matches:
        return ordered

    baseline_ids = {item["id"] for item in ordered}
    candidates = [dict(group, topic=(group["topics"] or [""])[0], reason="project", role="regular")
                  for group in groups if group["id"] not in baseline_ids and group["id"] in matches
                  and matches[group["id"]]["weight"] > 0]
    if not candidates:
        return ordered

    def score(item, against):
        topics = Counter(row["topic"] for row in against)
        publishers = Counter(publisher(row, feeds) for row in against)
        return _ranking_score(item, topics=topics, publishers=publishers, less=less_topics,
                              affinity=topic_affinity, feeds=feeds, term_affinity=compiled_terms)

    def bonus(item):
        return 1.75 * matches[item["id"]]["weight"]

    if len(ordered) < ISSUE_SIZE:
        candidate = max(candidates, key=lambda row: (score(row, ordered) + bonus(row), row["id"]))
        _attach_project(candidate, matches[candidate["id"]])
        return [*ordered, candidate]

    # Keep the other five stories fixed. A project match must improve the
    # decision once its bounded contribution and the rest of the issue count.
    trials = []
    for index, target in enumerate(ordered):
        if _is_protected(target, fixed_ids):
            continue
        others = ordered[:index] + ordered[index + 1:]
        current = score(target, others)
        for candidate in candidates:
            gain = score(candidate, others) + bonus(candidate) - current
            if gain > 0:
                trials.append((gain, -index, candidate["id"], candidate))
    if trials:
        _, position, _, candidate = max(trials, key=lambda row: row[:3])
        _attach_project(candidate, matches[candidate["id"]])
        ordered[-position] = candidate
    return ordered
