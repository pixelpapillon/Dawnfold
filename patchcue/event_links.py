"""Conservative, local links between reports in different editions."""

from __future__ import annotations

import re
from copy import deepcopy
from datetime import date, datetime
from numbers import Real

_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_CJK = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7ff]{2,}")
_GENERIC = frozenset(
    "about after against ahead also and article before being between brief by can could "
    "during from has have into latest more news report says story than that their this "
    "today update what when will with".split()
)


def _cjk_tokens(text):
    tokens = set()
    for part in _CJK.findall(text):
        tokens.update(part[index:index + 2] for index in range(len(part) - 1))
    return tokens


def _day(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _at(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, Real):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _topics(story):
    value = story.get("topics")
    if isinstance(value, str):
        value = [value]
    return frozenset(item.casefold().strip() for item in value or ()
                     if isinstance(item, str) and item.strip())


def _headline(story):
    value = story.get("title", story.get("headline"))
    return value.strip() if isinstance(value, str) else ""


def _tokens(story):
    text = _headline(story)
    tokens = {word.casefold() for word in _WORD.findall(text)
              if len(word) >= 4 and not word.isnumeric() and word.casefold() not in _GENERIC}
    tokens.update(_cjk_tokens(text))
    return tokens


def conflicting_anchors(left, right):
    """Reject conflicting named locations or numbered services when both are explicit."""
    for pattern in (
        r"\b(?:in|near|at|from) ([A-Z][a-z]+(?: [A-Z][a-z]+){0,2})\b",
        r"\|\s*([A-Z][a-z]+(?: [A-Z][a-z]+){0,2})\s*$",
        r"\b(?:route|line|flight|train) [A-Za-z]*([0-9]+)\b",
        r"([0-9]+)号线",
    ):
        first, second = set(re.findall(pattern, left)), set(re.findall(pattern, right))
        if first and second and first.isdisjoint(second):
            return True
    return False


def _materially_different(left, right):
    a = {token for token in _WORD.findall(left.casefold()) if token not in _GENERIC}
    b = {token for token in _WORD.findall(right.casefold()) if token not in _GENERIC}
    a.update(_cjk_tokens(left))
    b.update(_cjk_tokens(right))
    if not a or not b:
        return left.casefold() != right.casefold()
    return left.casefold() != right.casefold() and len(a & b) / len(a | b) < 0.8


def _followup_id(story):
    value = story.get("followup")
    if isinstance(value, dict):
        value = value.get("id")
    return value if isinstance(value, (str, int)) and not isinstance(value, bool) else None


def _rows(editions):
    """Yield ``(edition_day, story)`` from the supported local snapshot shapes."""
    if isinstance(editions, dict):
        if "stories" in editions:
            editions = [editions]
        else:
            editions = [value if isinstance(value, dict) else {"day": key, "stories": value}
                        for key, value in editions.items()]
    if not isinstance(editions, (list, tuple)):
        return
    for edition in editions:
        if isinstance(edition, dict) and isinstance(edition.get("stories"), list):
            edition_day = _day(edition.get("day"))
            for story in edition["stories"]:
                if isinstance(story, dict):
                    yield edition_day or _day(story.get("day")), story
        elif isinstance(edition, dict):
            yield _day(edition.get("day")), edition


def _version(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Real):
        return (float(value),)
    if isinstance(value, str):
        parts = re.findall(r"\d+", value)
        return tuple(int(part) for part in parts) if parts else None
    return None


def earlier(story, editions, day):
    """Return a likely earlier report, copied with its edition ``day``.

    This is deliberately a high-precision link, not an event-progress
    inference: a match only says that two reports are probably about the same
    thing.  Invalid inputs and individual malformed rows safely produce no
    link.
    """
    if not isinstance(story, dict):
        return None
    current_day = _day(day)
    current_at = _at(story.get("at"))
    current_title = _headline(story)
    topics = _topics(story)
    if current_day is None or current_at is None or not current_title or not topics:
        return None
    current_version = _version(story.get("version"))
    wanted = _followup_id(story)
    current_id = story.get("id")
    current_url = story.get("url")
    current_tokens = _tokens(story)
    candidates = []
    for edition_day, candidate in _rows(editions):
        if not isinstance(candidate, dict) or edition_day is None:
            continue
        candidate_day = _day(candidate.get("day")) or edition_day
        candidate_at = _at(candidate.get("at"))
        title = _headline(candidate)
        if (candidate_day is None or candidate_at is None or not title
                or candidate_day >= current_day or candidate_at >= current_at
                or not topics.intersection(_topics(candidate))
                or candidate.get("id") == current_id
                or (current_url is not None and candidate.get("url") == current_url)
                or conflicting_anchors(current_title, title)
                or not _materially_different(current_title, title)):
            continue
        if (current_day - candidate_day).days > 14:
            continue
        candidate_version = _version(candidate.get("version"))
        if current_version is not None and candidate_version is not None:
            if candidate_version >= current_version:
                continue
        exact = wanted is not None and candidate.get("id") == wanted
        overlap = len(current_tokens.intersection(_tokens(candidate)))
        # Without an explicit relation, require at least two concrete anchors.
        if not exact and overlap < 2:
            continue
        candidates.append((exact, overlap, candidate_at, candidate_day, candidate))
    if not candidates:
        return None
    _, _, _, candidate_day, selected = max(
        candidates, key=lambda item: (item[0], item[1], item[2], item[3])
    )
    result = deepcopy(selected)
    result["day"] = candidate_day.isoformat()
    return result
