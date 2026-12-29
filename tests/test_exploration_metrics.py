"""Synthetic checks for lean exploration metrics, parity, and memoization."""

import hashlib
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from patchcue import library, replay
from patchcue.core import DAY
from patchcue.sidebar import DEFAULTS, NEWS_DB_ID, NEWS_SCHEMA_VERSION

NOW = int(datetime(2026, 12, 28, 12, 0, tzinfo=UTC).timestamp())

ORIGINAL_TOP_LEVEL_KEYS = {
    "days", "timezone", "articles", "publication_days", "days_without_articles",
    "missing_days", "lookback", "windows", "caveat", "sampling_caveat", "availability",
    "supply_definition", "selectable_supply_definition", "supply_days", "supply",
    "profiles",
}
PROFILE_KEYS = {
    "days", "empty_days", "full_days", "partial_days", "articles", "first_seen",
    "repeated_unread", "exploration", "keyword_matches", "window_articles",
    "distinct_events", "topics", "sources", "publishers", "top_publisher_share",
    "top_two_publisher_share", "publisher_hhi", "repeated_event_rate",
    "mean_distinct_events_per_day", "strata", "selectable_strata", "selectable_supply",
}
ZERO_SECTION = {"articles": 0, "share_of_articles": 0.0, "days_with_any": 0}
ZERO_ALTERNATE = {
    "articles": 0, "share_of_articles": 0.0, "alternate_entries": 0,
    "distinct_publishers": 0, "days_with_any": 0,
}
ZERO_REPEATED = {
    "articles": 0, "share_of_articles": 0.0, "distinct_articles": 0, "days_with_any": 0,
}


def story(number, at, topic, source, title=None):
    token = hashlib.sha256(f"exploration-{number}".encode()).hexdigest()[:12]
    return {
        "id": f"{number:024x}",
        "title": title or f"{token} report {number:04d}",
        "summary": "",
        "at": at,
        "url": f"https://example.invalid/{number}",
        "source": source,
        "topics": [topic],
        "kind": "article",
    }


def write_db(path, stories):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
        library.initialize(conn)
        library.put(conn, stories)
        conn.execute(f"PRAGMA user_version = {NEWS_SCHEMA_VERSION}")
    return path


def replay_stories(stories):
    with tempfile.TemporaryDirectory() as tmp:
        return replay.replay(
            write_db(Path(tmp) / "news.sqlite3", stories), now=NOW
        )


def mixed_stories():
    topics = ("world", "economy", "technology", "science", "climate", "culture", "society")
    feeds = (
        "bbc", "bbc-business", "dw", "global-voices", "guardian-environment",
        "guardian-culture", "guardian-society", "quanta", "smithsonian", "ars", "ieee",
    )
    stories = []
    number = 0
    for offset in range(10, 0, -1):
        for slot in range(7):
            number += 1
            stories.append(story(
                number,
                NOW - offset * DAY + slot * 60,
                topics[(offset + slot) % len(topics)],
                feeds[(offset * 3 + slot) % len(feeds)],
            ))
    for slot in range(7):
        number += 1
        stories.append(story(
            number,
            NOW - 3600 + slot * 10,
            topics[slot % len(topics)],
            feeds[slot % len(feeds)],
        ))
    shared = "Harbor observatory reports rare comet passage"
    stories += [
        story(1001, NOW - 2000, "science", "quanta", title=shared),
        story(1002, NOW - 2100, "science", "smithsonian", title=shared),
        story(1003, NOW - 2200, "science", "quanta",
              title="Museum of coastal history reopens"),
        story(1004, NOW - 2300, "world", "bbc",
              title="Election commission publishes final turnout"),
        story(1005, NOW - 2400, "science", "ars",
              title="New telescope begins survey of southern sky"),
    ]
    return stories


class ExplorationMetricsTests(unittest.TestCase):
    def test_follow_near_outside_and_alternate_coverage_are_reported_separately(self):
        title = "Harbor theatre restoration ceremony draws crowds"
        stories = [
            story(1, NOW - 3600, "culture", "guardian-culture", title=title),
            story(2, NOW - 3600, "culture", "smithsonian", title=title),
            story(3, NOW - 3700, "culture", "guardian-society"),
            story(4, NOW - 3800, "culture", "bbc"),
            story(5, NOW - 3900, "culture", "dw"),
            story(6, NOW - 4000, "culture", "global-voices"),
            story(7, NOW - 3500, "science", "quanta"),
            story(8, NOW - 1000, "technology", "ars"),
            story(9, NOW - 4100, "culture", "smithsonian"),
            story(10, NOW - 3000, "climate", "guardian-environment"),
        ]
        result = replay_stories(stories)
        profiles = result["exploration"]["profiles"]

        base = profiles["culture-0"]
        self.assertEqual(base["follow_retention"], {
            "articles": 6, "share_of_articles": 1.0, "days_with_any": 1,
        })
        self.assertEqual(base["near_discovery"], ZERO_SECTION)
        self.assertEqual(base["outside_yield"], ZERO_SECTION)
        self.assertEqual(base["alternate_coverage"], {
            "articles": 1, "share_of_articles": 0.1667, "alternate_entries": 1,
            "distinct_publishers": 1, "days_with_any": 1,
        })
        self.assertEqual(base["repeated_exposure"], ZERO_REPEATED)

        near_only = profiles["culture-1"]
        self.assertEqual(near_only["follow_retention"], {
            "articles": 5, "share_of_articles": 0.8333, "days_with_any": 1,
        })
        self.assertEqual(near_only["near_discovery"], {
            "articles": 1, "share_of_articles": 0.1667, "days_with_any": 1,
        })
        self.assertEqual(near_only["outside_yield"], ZERO_SECTION)
        self.assertEqual(near_only["alternate_coverage"]["articles"], 1)
        self.assertEqual(near_only["alternate_coverage"]["share_of_articles"], 0.1667)

        for key in ("culture-2", "culture-3"):
            cell = profiles[key]
            self.assertEqual(cell["follow_retention"], {
                "articles": 4, "share_of_articles": 0.6667, "days_with_any": 1,
            })
            self.assertEqual(cell["near_discovery"], {
                "articles": 1, "share_of_articles": 0.1667, "days_with_any": 1,
            })
            self.assertEqual(cell["outside_yield"], {
                "articles": 1, "share_of_articles": 0.1667, "days_with_any": 1,
            })
            self.assertEqual(cell["alternate_coverage"], {
                "articles": 1, "share_of_articles": 0.1667, "alternate_entries": 1,
                "distinct_publishers": 1, "days_with_any": 1,
            })

        baseline = result["profiles"]
        self.assertEqual(baseline["culture-0"]["exploration"], 0)
        self.assertEqual(baseline["culture-1"]["exploration"], 1)
        self.assertEqual(baseline["culture-2"]["exploration"], 2)
        self.assertEqual(baseline["culture-3"]["exploration"], 2)

    def test_keyword_match_is_not_follow_or_outside_yield(self):
        stories = [
            story(1, NOW - 3000, "science", "quanta",
                  title="Museum of coastal history reopens"),
            story(2, NOW - 1000, "culture", "guardian-culture"),
            story(3, NOW - 1100, "culture", "smithsonian"),
            story(4, NOW - 1200, "culture", "bbc"),
            story(5, NOW - 1300, "culture", "dw"),
            story(6, NOW - 1400, "culture", "global-voices"),
        ]
        result = replay_stories(stories)
        baseline = result["profiles"]["culture-0"]
        self.assertEqual(baseline["articles"], 6)
        self.assertEqual(baseline["keyword_matches"], 1)
        self.assertEqual(baseline["exploration"], 0)
        cell = result["exploration"]["profiles"]["culture-0"]
        self.assertEqual(cell["follow_retention"], {
            "articles": 5, "share_of_articles": 0.8333, "days_with_any": 1,
        })
        self.assertEqual(cell["outside_yield"], ZERO_SECTION)
        self.assertEqual(cell["near_discovery"], ZERO_SECTION)

    def test_repeated_exposure_counts_unread_repeats_and_unique_ids(self):
        sources = ("quanta", "ars", "ieee", "ted", "bbc", "dw", "global-voices")
        stories = [
            story(number, NOW - 2 * DAY, "science", source)
            for number, source in enumerate(sources, 1)
        ]
        result = replay_stories(stories)
        baseline = result["profiles"]["science-0"]
        self.assertEqual(baseline["articles"], 11)
        self.assertEqual(baseline["first_seen"], 7)
        self.assertEqual(baseline["repeated_unread"], 4)
        cell = result["exploration"]["profiles"]["science-0"]
        self.assertEqual(cell["repeated_exposure"], {
            "articles": 4, "share_of_articles": 0.3636,
            "distinct_articles": 4, "days_with_any": 2,
        })
        self.assertEqual(cell["follow_retention"], {
            "articles": 11, "share_of_articles": 1.0, "days_with_any": 3,
        })
        self.assertEqual(cell["near_discovery"], ZERO_SECTION)
        self.assertEqual(cell["outside_yield"], ZERO_SECTION)
        self.assertEqual(cell["alternate_coverage"], ZERO_ALTERNATE)

    def test_alternate_coverage_counts_entries_and_dedupes_publisher_brands(self):
        title = "Harbor library restores ancient map collection"
        stories = [
            story(1, NOW - 3600, "culture", "quanta", title=title),
            story(2, NOW - 3700, "culture", "guardian-culture", title=title),
            story(3, NOW - 3800, "culture", "guardian-society", title=title),
        ]
        result = replay_stories(stories)
        cell = result["exploration"]["profiles"]["culture-0"]
        self.assertEqual(cell["alternate_coverage"], {
            "articles": 1, "share_of_articles": 1.0, "alternate_entries": 2,
            "distinct_publishers": 1, "days_with_any": 1,
        })
        self.assertEqual(cell["follow_retention"], {
            "articles": 1, "share_of_articles": 1.0, "days_with_any": 1,
        })
        self.assertEqual(cell["near_discovery"], ZERO_SECTION)
        self.assertEqual(cell["outside_yield"], ZERO_SECTION)

    def test_empty_snapshot_exploration_uses_zero_sentinels_and_keeps_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = replay.replay(
                write_db(Path(tmp) / "news.sqlite3", []), now=NOW
            )
        exploration = result["exploration"]
        self.assertEqual(
            set(exploration), {"schema", "definitions", "limits", "caveat", "profiles"}
        )
        self.assertEqual(exploration["schema"], 1)
        self.assertEqual(exploration["caveat"], replay.EXPLORATION_CAVEAT)
        self.assertEqual(exploration["definitions"], replay.EXPLORATION_DEFINITIONS)
        self.assertEqual(exploration["limits"], replay.EXPLORATION_LIMITS)
        self.assertEqual(set(exploration["profiles"]), set(result["profiles"]))
        self.assertEqual(set(result), ORIGINAL_TOP_LEVEL_KEYS | {"exploration"})
        self.assertIn("ideology", exploration["limits"]["inference"].lower())
        self.assertIn("not viewpoint", exploration["caveat"].lower())
        for name, cell in exploration["profiles"].items():
            with self.subTest(profile=name):
                self.assertEqual(set(cell), set(replay.EXPLORATION_SECTIONS))
                self.assertEqual(cell["follow_retention"], ZERO_SECTION)
                self.assertEqual(cell["general_coverage"], ZERO_SECTION)
                self.assertEqual(cell["near_discovery"], ZERO_SECTION)
                self.assertEqual(cell["outside_yield"], ZERO_SECTION)
                self.assertEqual(cell["alternate_coverage"], ZERO_ALTERNATE)
                self.assertEqual(cell["repeated_exposure"], ZERO_REPEATED)
                for leaf in cell.values():
                    self.assertFalse(any(
                        word in key
                        for key in leaf
                        for word in ("ideology", "stance", "viewpoint", "perspective")
                    ))
                self.assertEqual(set(result["profiles"][name]), PROFILE_KEYS)

    def test_replay_parity_with_direct_simulate_and_original_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = write_db(Path(tmp) / "news.sqlite3", mixed_stories())
            stories = replay.archive(db, NOW)
            checkpoints, _start, _today = replay.timeline(NOW)
            expected_profiles = {}
            for label, (topics, muted, keywords) in replay.PROFILES.items():
                for level in range(4):
                    prefs = dict(
                        DEFAULTS, topics=topics, muted=muted,
                        keywords=keywords, explore=level,
                    )
                    expected_profiles[f"{label}-{level}"] = replay.simulate(
                        stories, checkpoints, prefs
                    )
            result = replay.replay(db, now=NOW)
            second = replay.replay(db, now=NOW)
        self.assertEqual(result, second)
        self.assertEqual(result["profiles"], expected_profiles)
        self.assertEqual(set(result), ORIGINAL_TOP_LEVEL_KEYS | {"exploration"})
        for name, metrics in result["profiles"].items():
            with self.subTest(profile=name):
                self.assertEqual(set(metrics), PROFILE_KEYS)
                self.assertEqual(set(expected_profiles[name]), PROFILE_KEYS)
                cell = result["exploration"]["profiles"][name]
                self.assertEqual(set(cell), set(replay.EXPLORATION_SECTIONS))
                self.assertEqual(
                    cell["near_discovery"]["articles"] + cell["outside_yield"]["articles"],
                    metrics["exploration"],
                )
                self.assertEqual(
                    cell["repeated_exposure"]["articles"], metrics["repeated_unread"]
                )
                self.assertEqual(
                    cell["follow_retention"]["articles"] + metrics["exploration"]
                    + metrics["keyword_matches"] + cell["world_coverage"]["articles"]
                    + cell["general_coverage"]["articles"],
                    metrics["articles"],
                )
                total = metrics["articles"]
                for section in ("follow_retention", "world_coverage", "general_coverage", "near_discovery", "outside_yield"):
                    expected_share = (
                        round(cell[section]["articles"] / total, 4) if total else 0.0
                    )
                    self.assertEqual(
                        cell[section]["share_of_articles"], expected_share, section
                    )

    def test_scoped_memoization_and_replay_performance_guard(self):
        stories = mixed_stories()
        real_count_events = replay._count_events
        keys = []

        def counting(candidates):
            keys.append(tuple(item["id"] for item in candidates))
            return real_count_events(candidates)

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("patchcue.replay._count_events", side_effect=counting),
        ):
            db = write_db(Path(tmp) / "news.sqlite3", stories)
            first = replay.replay(db, now=NOW)
            first_calls = len(keys)
            second = replay.replay(db, now=NOW)
            second_calls = len(keys) - first_calls
        self.assertEqual(first, second)
        self.assertEqual(first_calls, second_calls)
        self.assertGreater(first_calls, 0)
        # 19 empty checkpoints share one key; 11 non-empty checkpoints contribute at
        # most one raw key each and at most 12 selectable keys (one per profile cell).
        self.assertLessEqual(first_calls, 1 + 11 + 11 * 12)
        # Without the per-replay memo every cell/checkpoint would call grouping twice.
        self.assertLess(first_calls, 12 * 30 * 2)


if __name__ == "__main__":
    unittest.main()
