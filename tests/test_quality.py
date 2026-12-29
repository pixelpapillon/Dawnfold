"""Quality checks for keyword selection, reservations, and feedback expiry."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from patchcue.core import DAY
from patchcue.news import select_issue
from patchcue.sidebar import DEFAULTS, Newsroom

NOW = 1_800_000_000

def story(ident, topic, *, title=None, summary="", source="bbc"):
    return {
        "id": f"{ident:024x}",
        "title": title if title is not None else f"Brief {ident}",
        "url": f"https://example.com/{ident}",
        "summary": summary,
        "at": NOW - ident,
        "topics": [topic],
        "kind": "article",
        "source": source,
    }

class KeywordSelection(unittest.TestCase):
    def test_cjk_keyword_matches_inside_unspaced_text(self):
        prefs = dict(DEFAULTS, keywords=["气候"])
        articles = [
            story(1, "world", title="全球气候变化"),
            story(2, "world", title="Brief report", summary="最新气候消息"),
        ]
        edition = select_issue(articles, prefs, set(), NOW)
        self.assertEqual({item["id"] for item in edition}, {item["id"] for item in articles})
        self.assertEqual({item["reason"] for item in edition}, {"keyword"})
        self.assertEqual({item["keyword"] for item in edition}, {"气候"})

    def test_ascii_phrases_require_word_boundaries(self):
        prefs = dict(DEFAULTS, keywords=["art", "New York"])
        articles = [
            story(1, "world", title="Modern art today"),
            story(2, "world", title="New York City museums"),
            story(3, "world", title="Chart of accounts"),
            story(4, "world", title="Article on museums"),
            story(5, "world", title="New Yorker profile"),
            story(6, "world", title="Brief report", summary="A new yorker writes"),
        ]
        edition = select_issue(articles, prefs, set(), NOW)
        matched = {item["id"]: item["keyword"] for item in edition if item["reason"] == "keyword"}
        self.assertEqual(matched, {articles[0]["id"]: "art", articles[1]["id"]: "New York"})

class Reservations(unittest.TestCase):
    def test_keyword_follow_and_exploration_slots_survive_full_supply(self):
        prefs = dict(DEFAULTS, topics=["science"], keywords=["quantum"], explore=2)
        articles = [story(n, "science") for n in range(1, 9)]
        keyword = story(20, "culture", title="Quantum computing milestone")
        adjacent = story(21, "technology")
        outside = story(22, "world")
        edition = select_issue(articles + [keyword, adjacent, outside], prefs, set(), NOW)
        self.assertEqual(len(edition), 6)
        self.assertEqual([item["id"] for item in edition if item["reason"] == "keyword"],
                         [keyword["id"]])
        self.assertEqual(sum(item["reason"] == "follow" for item in edition), 3)
        self.assertEqual(
            sorted((item["discovery"], item["topic"])
                   for item in edition if item["reason"] == "explore"),
            [("adjacent", "technology"), ("outside", "world")],
        )

class FeedbackWindow(unittest.TestCase):
    def test_less_feedback_expires_after_fourteen_days(self):
        start = 1_800_000_000
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("patchcue.sidebar.time.time", return_value=start):
                room = Newsroom(Path(tmp) / "news.db")
                state = room.topic_feedback({"topic": "culture", "action": "less"})
            self.assertEqual(state["less"], {"culture": start + 14 * DAY})
            with mock.patch("patchcue.sidebar.time.time", return_value=start + 14 * DAY - 1):
                self.assertIn("culture", room.snapshot()["less"])
            with mock.patch("patchcue.sidebar.time.time", return_value=start + 14 * DAY):
                self.assertNotIn("culture", room.snapshot()["less"])
