"""Pure reading-feedback and follow-up policies.

The functions in this module only transform caller-owned dictionaries.  They
do not read files, contact feeds, or retain recommendation-only context.
"""

import re
import unicodedata
from copy import deepcopy
from urllib.parse import urlsplit

from .core import DAY
from .event_links import conflicting_anchors

NINETY_DAYS = 90 * DAY
MAX_FEEDBACK = 600
MAX_TRACKED = 32
MAX_DERIVED_TERMS = 8
MAX_PERSONALIZATION_TOPICS = 7
MAX_PERSONALIZATION_TERMS = 12

_REASONS = {"edition", "explore", "follow", "keyword", "project", "reading", "recurring", "search", "world"}
_ROLES = {"world", "focus", "explore", "regular"}
_GENERIC = {
    "about", "after", "amid", "analysis", "and", "announcement", "around",
    "before", "being", "between", "breaking", "could", "event", "from",
    "has", "have", "into", "latest", "more", "news", "report", "says",
    "than", "that", "the", "their", "this", "update", "what", "with",
}
_TERM_STOP = {
    "announce", "announced", "announces", "day", "find", "finds", "first", "found",
    "month", "new", "newer", "observe", "observed", "observer", "reported", "reports",
    "reveal", "revealed", "reveals", "said", "say", "says", "second", "show", "shown",
    "shows", "story", "summary", "third", "today", "week", "year",
}


def _at(value):
    return value if type(value) is int else None


def _topics(value):
    if not isinstance(value, (list, tuple, set)):
        return []
    return [item for item in value if isinstance(item, str) and item.strip()]


def _decay(age):
    """Linear bounded decay over 90 days."""
    if age < 0 or age > NINETY_DAYS:
        return 0.0
    return 1.0 - age / NINETY_DAYS


def feedback_affinity(state, now):
    """Return topic affinity from recent saved stories and exposed feedback."""
    if not isinstance(state, dict) or type(now) is not int:
        return {}
    scores = {}
    saved = state.get("saved", ())
    if isinstance(saved, dict):
        saved = list(saved.values())
    if isinstance(saved, (list, tuple)):
        seen_saved = set()
        for item in saved:
            if not isinstance(item, dict):
                continue
            saved_id = item.get("id")
            if isinstance(saved_id, str):
                if saved_id in seen_saved:
                    continue
                seen_saved.add(saved_id)
            at = _at(item.get("savedAt"))
            if at is None:
                continue
            factor = _decay(now - at)
            if not factor:
                continue
            for topic in _topics(item.get("topics")):
                scores[topic] = scores.get(topic, 0.0) + 1.25 * factor

    feedback = state.get("reading_feedback", {})
    if not isinstance(feedback, dict):
        feedback = {}
    for item in feedback.values():
        if not isinstance(item, dict):
            continue
        at = _at(item.get("at"))
        if at is None:
            continue
        factor = _decay(now - at)
        if not factor or item.get("action") not in {"read", "skip"}:
            continue
        weight = 0.35 if item["action"] == "read" else -0.6
        for topic in _topics(item.get("topics")):
            scores[topic] = scores.get(topic, 0.0) + weight * factor
    return {topic: max(-1.5, min(1.5, value)) for topic, value in scores.items()}


def _clean_terms(values):
    if not isinstance(values, (list, tuple)):
        return []
    result = []
    for value in values:
        if not isinstance(value, str):
            continue
        term = value.strip().lower()
        if (not term or len(term) > 32 or term in result
                or len(result) >= MAX_DERIVED_TERMS):
            continue
        result.append(term)
    return result


def _story_terms(story):
    """Derive a small bounded list from public title/summary words only."""
    if not isinstance(story, dict):
        return []
    result = []

    def add(text):
        if not isinstance(text, str):
            return
        normalized = unicodedata.normalize("NFKC", text).lower()
        for term in re.findall(r"[a-z][a-z0-9_-]{2,}|[\u3400-\u9fff]{2,4}", normalized):
            if (term in _GENERIC or term in _TERM_STOP or len(term) > 32
                    or term in result or len(result) >= MAX_DERIVED_TERMS):
                continue
            result.append(term)

    add(story.get("title"))
    add(story.get("summary"))
    return result


def _public_record(value):
    return value if isinstance(value, dict) else None


def _record_map(value):
    if isinstance(value, dict):
        return [item for item in value.values() if isinstance(item, dict)]
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, dict)]
    return []


def _smooth(value):
    return round(value / (1.0 + value), 4) if value > 0 else 0.0


def personalization(state, now):
    """Learn bounded, smoothed topic and term weights from explicit reading.

    Only saved public story records, read actions and the small ``terms`` list
    stored by :func:`record_feedback` are read.  Arbitrary raw text or log
    fields in the state are ignored.  An ordinary skip affects only that item:
    it contributes no negative topic/term weight and cancels a read click from
    the same article.
    """
    empty = {"topics": {}, "terms": {}}
    if not isinstance(state, dict) or type(now) is not int:
        return empty

    records = {}
    for story in _record_map(state.get("stories")):
        if isinstance(story.get("id"), str):
            records.setdefault(story["id"], story)
    for story in _record_map(state.get("saved")):
        if isinstance(story.get("id"), str):
            records.setdefault(story["id"], story)
    for story in _record_map(state.get("tracked_stories")):
        if isinstance(story.get("id"), str):
            records.setdefault(story["id"], story)

    topic_scores, term_scores = {}, {}
    seen_saved = set()
    for story in _record_map(state.get("saved")):
        ident = story.get("id")
        if isinstance(ident, str):
            if ident in seen_saved:
                continue
            seen_saved.add(ident)
        at = _at(story.get("savedAt"))
        if at is None:
            continue
        factor = _decay(now - at)
        if not factor:
            continue
        weight = 1.25 * factor
        for topic in _topics(story.get("topics")):
            topic_scores[topic] = topic_scores.get(topic, 0.0) + weight
        for term in _story_terms(story):
            term_scores[term] = term_scores.get(term, 0.0) + weight

    feedback = state.get("reading_feedback", {})
    if not isinstance(feedback, dict):
        feedback = {}
    reads, skipped = {}, set()
    for key, item in feedback.items():
        if not isinstance(key, str) or not isinstance(item, dict):
            continue
        at = _at(item.get("at"))
        if at is None or not 0 <= now - at <= NINETY_DAYS:
            continue
        action = item.get("action")
        if action not in {"read", "skip"}:
            continue
        factor = _decay(now - at)
        if not factor:
            continue
        explicit_id = item.get("storyId", item.get("id"))
        if isinstance(explicit_id, str) and explicit_id:
            ident = explicit_id
        elif key.endswith((":read", ":skip")):
            ident = key.rsplit(":", 1)[0]
        else:
            ident = key
        if action == "skip":
            skipped.add(ident)
            continue
        previous = reads.get(ident)
        if previous is None or at > previous[0]["at"]:
            reads[ident] = (item, factor)

    for ident, (item, factor) in reads.items():
        if ident in skipped or ident in seen_saved:
            continue
        weight = 0.5 * factor
        topics = _topics(item.get("topics"))
        if not topics and ident in records:
            topics = _topics(records[ident].get("topics"))
        for topic in topics:
            topic_scores[topic] = topic_scores.get(topic, 0.0) + weight
        terms = _clean_terms(item.get("terms"))
        if not terms and ident in records:
            terms = _story_terms(records[ident])
        for term in terms:
            term_scores[term] = term_scores.get(term, 0.0) + weight

    def bounded(scores, limit):
        ranked = sorted(
            ((key, _smooth(value)) for key, value in scores.items() if value > 0),
            key=lambda pair: (-pair[1], pair[0]),
        )[:limit]
        return {key: value for key, value in ranked if value > 0}

    return {
        "topics": bounded(topic_scores, MAX_PERSONALIZATION_TOPICS),
        "terms": bounded(term_scores, MAX_PERSONALIZATION_TERMS),
    }


def record_feedback(events, story, action, now):
    """Keep independent read and skip events so either action can be undone."""
    events = events if isinstance(events, dict) else {}
    if not isinstance(story, dict) or not isinstance(story.get("id"), str):
        return events
    if type(now) is not int or action not in {"read", "unread", "hide", "undo"}:
        return events
    valid = {}
    for key, value in events.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            continue
        verb = value.get("action")
        at = _at(value.get("at"))
        if at is None or not 0 <= now - at <= NINETY_DAYS or verb not in ("read", "skip"):
            continue
        # Accept existing per-story entries as well as keys for each action.
        slot = key if key.endswith(f":{verb}") else f"{key}:{verb}"
        entry = {"action": verb, "at": at, "topics": _topics(value.get("topics"))}
        terms = _clean_terms(value.get("terms"))
        if terms:
            entry["terms"] = terms
        valid[slot] = entry
    verb = "read" if action in ("read", "unread") else "skip"
    slot = f'{story["id"]}:{verb}'
    if action in ("unread", "undo"):
        valid.pop(slot, None)
    elif slot not in valid:
        entry = {"action": verb, "at": now, "topics": _topics(story.get("topics"))}
        terms = _story_terms(story)
        if terms:
            entry["terms"] = terms
        valid[slot] = entry
    elif "terms" not in valid[slot]:
        terms = _story_terms(story)
        if terms:
            valid[slot]["terms"] = terms
    newest = sorted(valid.items(), key=lambda pair: (pair[1]["at"], pair[0]), reverse=True)
    bounded = dict(newest[:MAX_FEEDBACK])
    # A newly recorded action must not disappear merely because older entries
    # happen to have the same timestamp.
    if slot in valid and slot not in bounded:
        bounded.pop(next(reversed(bounded)), None)
        bounded[slot] = valid[slot]
    return bounded


def track_story(story, now):
    """Make a local, recommendation-context-free story record."""
    if not isinstance(story, dict):
        return {}
    result = {}
    for key in ("id", "title", "source", "url", "topics", "summary", "at"):
        if key in story:
            result[key] = deepcopy(story[key])
    result["followedAt"] = now
    return result


def _url_key(url):
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    return parts.netloc.lower(), parts.path.rstrip("/"), parts.query


def _words(text):
    text = unicodedata.normalize("NFKC", text or "")
    words = re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}|[\u3400-\u9fff]{2,}", text)
    return {
        word.lower() for word in words
        if not (word.isupper() and len(word) > 1) and word.lower() not in _GENERIC
    }


def _title_similarity(left, right):
    a, b = _words(left), _words(right)
    return len(a & b) / max(1, min(len(a), len(b)))


def _same_title(left, right):
    def normalize(value):
        return re.sub(r"\W+", "", unicodedata.normalize("NFKC", value or "").lower())

    return normalize(left) == normalize(right)


def _normal_story(item):
    if not isinstance(item, dict) or not isinstance(item.get("id"), str):
        return None
    result = {
        key: item.get(key)
        for key in ("id", "title", "source", "url", "topics", "summary", "at", "publishedAt", "followedAt")
    }
    result["topics"] = _topics(result["topics"])
    result["title"] = result["title"] if isinstance(result["title"], str) else ""
    result["summary"] = result["summary"] if isinstance(result["summary"], str) else ""
    result["url_key"] = _url_key(result["url"])
    return result


def followups(candidates, tracked, now):
    """Associate later, substantive coverage with at most 32 tracked seeds."""
    if isinstance(candidates, dict):
        candidates = list(candidates.values())
    if isinstance(tracked, dict):
        tracked = list(tracked.values())
    if not isinstance(candidates, (list, tuple)) or not isinstance(tracked, (list, tuple)):
        return {}
    seeds = [_normal_story(item) for item in tracked[:MAX_TRACKED]]
    seeds = [item for item in seeds if item is not None]
    normalized = [_normal_story(item) for item in candidates]
    normalized = [item for item in normalized if item is not None]
    output = {}
    used_urls = set()
    seen_titles = set()
    for candidate in sorted(normalized, key=lambda item: item["id"]):
        url = candidate["url_key"]
        if not url or url in used_urls:
            continue
        if any(url == seed["url_key"] for seed in seeds):
            continue
        cat = _at(candidate.get("publishedAt"))
        if cat is None:
            cat = _at(candidate.get("at"))
        if cat is None or cat > now:
            continue
        title_key = re.sub(r"\W+", "", candidate["title"].lower())
        if title_key in seen_titles:
            continue
        best = None
        for seed in seeds:
            sat = _at(seed.get("followedAt"))
            if sat is None:
                sat = _at(seed.get("at"))
            if sat is None or not 0 < cat - sat <= NINETY_DAYS:
                continue
            shared_topics = set(candidate["topics"]) & set(seed["topics"])
            if not shared_topics:
                continue
            if (_same_title(candidate["title"], seed["title"])
                    or conflicting_anchors(candidate["title"], seed["title"])):
                continue
            title_shared = _words(candidate["title"]) & _words(seed["title"])
            shared = _words(candidate["title"] + " " + candidate["summary"]) & _words(
                seed["title"] + " " + seed["summary"]
            )
            if len(title_shared) < 1 or len(shared) < 2:
                continue
            if _title_similarity(candidate["title"], seed["title"]) >= 0.8:
                continue
            score = (len(shared), len(shared_topics), -cat)
            if best is None or score > best[0]:
                best = (score, seed)
        if best is None:
            continue
        seed = best[1]
        output[candidate["id"]] = {
            key: seed.get(key) for key in ("id", "title", "source", "url") if seed.get(key) is not None
        }
        used_urls.add(url)
        seen_titles.add(title_key)
    return dict(sorted(output.items())[:MAX_TRACKED])


def _public_story(story):
    if not isinstance(story, dict):
        return {}
    allowed = ("id", "title", "source", "url", "topics", "summary", "at", "topic", "kind")
    result = {key: deepcopy(story[key]) for key in allowed if key in story}
    reason = story.get("reason")
    if isinstance(reason, str) and reason.lower() in _REASONS:
        result["reason"] = reason.lower()
    role = story.get("role")
    if isinstance(role, str) and role.lower() in _ROLES:
        result["role"] = role.lower()
    if story.get("discovery") in ("adjacent", "outside", "variety"):
        result["discovery"] = story["discovery"]
    coverage = story.get("coverage")
    result["coverage"] = [_related(row) for row in coverage if isinstance(row, dict)][:2] if isinstance(coverage, list) else []
    if isinstance(story.get("followup"), dict):
        result["followup"] = _related(story["followup"])
    return result


def _related(story):
    return {key: story[key] for key in ("id", "title", "source", "url")
            if isinstance(story.get(key), str)}


def edition_record(issue, day, now):
    """Create an immutable public record of an issue."""
    rows = issue if isinstance(issue, (list, tuple)) else []
    return {
        "day": day,
        "publishedAt": now,
        "stories": [_public_story(story) for story in rows],
    }
