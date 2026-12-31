"""Find prior coverage relevant to a candidate issue."""

import re

from . import evidence
from .core import DAY


def _fingerprint(story):
    summary = story.get("summary")
    if not isinstance(summary, str):
        return None
    summary = " ".join(re.findall(r"\w+", summary.casefold()))
    return summary if len(summary) >= 48 and len(set(summary)) >= 12 else None


def prior_coverage(editions, stories, today, now):
    """Return exact reprints and documented updates to already published links.

    The calendar key restricts this to earlier editions; a manual refresh must
    be able to include unchanged stories from the current issue.
    """
    previous, reprints = {}, {}
    for day, edition in sorted(editions.items(), reverse=True):
        if day >= today or now - edition.get("publishedAt", 0) > 14 * DAY:
            continue
        for story in edition.get("stories", ()):
            previous.setdefault((story["id"], story.get("source")), (story, day))
            fingerprint = _fingerprint(story)
            if fingerprint:
                reprints.setdefault(fingerprint, set()).add(story["id"])
    duplicates, updates = set(), {}
    for story in stories:
        if not isinstance(story, dict) or not isinstance(story.get("id"), str):
            continue
        ident = story["id"]
        article = (ident, story.get("source"))
        if article in previous:
            original, day = previous[article]
            result = evidence.compare(original, story)
            if result.get("status") == "updated":
                updates[ident] = dict(
                    {key: original[key] for key in ("id", "title", "url", "source") if key in original},
                    day=day,
                )
            continue
        if _fingerprint(story) in reprints:
            duplicates.add(ident)
    return duplicates, updates
