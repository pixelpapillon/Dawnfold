"""Synthetic snapshot tests for the offline archive replay."""

import hashlib
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from datetime import UTC, datetime, time as clock_time, timedelta
from pathlib import Path
from unittest.mock import patch

from patchcue import library, replay
from patchcue.core import DAY, Invalid
from patchcue.news import FEEDS
from patchcue.sidebar import DEFAULTS, NEWS_DB_ID, NEWS_SCHEMA_VERSION

NOW = int(datetime(2026, 12, 28, 12, 0, tzinfo=UTC).timestamp())
WORDS = (
    "harbor", "lantern", "orchard", "meadow", "canyon", "quartz", "velvet", "summit",
    "ripple", "ember", "falcon", "glacier", "cobalt", "willow", "tundra", "beacon",
    "marble", "saffron", "compass", "prairie", "cinder", "dahlia", "osprey", "granite",
)
ROTATION = (
    ("science", "quanta"),
    ("culture", "guardian-culture"),
    ("world", "bbc"),
    ("climate", "guardian-environment"),
    ("society", "guardian-society"),
    ("economy", "bbc-business"),
    ("technology", "ars"),
    ("science", "smithsonian"),
)
ROTATION_SOURCES = {source for _topic, source in ROTATION}
ROTATION_PUBLISHERS = {
    "Ars Technica": 5,
    "BBC News": 11,
    "Quanta Magazine": 7,
    "Smithsonian Magazine": 5,
    "The Guardian": 18,
}


def make_story(number, at, topic="science", source="quanta", title=None, summary=""):
    token = hashlib.sha256(f"fixture-{number}".encode()).hexdigest()[:10]
    return {
        "id": f"{number:024x}",
        "title": title if title is not None else f"{WORDS[number % len(WORDS)]} {token} {number:03d}",
        "summary": summary,
        "at": at,
        "url": f"https://example.invalid/{number}",
        "source": source,
        "topics": [topic],
        "kind": "article",
    }


def write_db(path, stories=(), *, app_id=NEWS_DB_ID, table=True):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(f"PRAGMA application_id = {app_id}")
        if table:
            library.initialize(conn)
            library.put(conn, stories)
        conn.execute(f"PRAGMA user_version = {NEWS_SCHEMA_VERSION}")
    return path


def sample_stories(now):
    """Two stories on day offsets 29/28 and 20..0, leaving a one-week archive gap."""
    today = datetime.fromtimestamp(now, UTC).date()
    stories = []
    number = 0
    for offset in [29, 28, *range(0, 21)]:
        for hour in (9, 10):
            number += 1
            topic, source = ROTATION[(offset * 2 + (hour - 9)) % len(ROTATION)]
            at = int(
                datetime.combine(
                    today - timedelta(days=offset), clock_time(hour, 0), tzinfo=UTC
                ).timestamp()
            )
            stories.append(make_story(number, at, topic=topic, source=source))
    return stories


class ReplayArchive(unittest.TestCase):
    def test_timeline_uses_thirty_utc_calendar_days(self):
        checkpoints, start, today = replay.timeline(NOW)
        self.assertEqual(len(checkpoints), 30)
        self.assertEqual(checkpoints[-1], NOW)
        self.assertEqual(
            checkpoints[0], int(datetime(2026, 11, 29, 23, 59, 59, tzinfo=UTC).timestamp())
        )
        self.assertEqual(
            start, int(datetime(2026, 11, 29, 0, 0, 0, tzinfo=UTC).timestamp())
        )
        self.assertEqual(today.isoformat(), "2026-12-28")
        dates = [datetime.fromtimestamp(checkpoint, UTC).date() for checkpoint in checkpoints]
        self.assertEqual(len(set(dates)), 30)
        self.assertEqual(dates[0].isoformat(), "2026-11-29")
        self.assertEqual(dates[-1].isoformat(), "2026-12-28")

    def test_midnight_utc_checkpoint_boundary(self):
        midnight = int(datetime(2026, 12, 28, 0, 0, 0, tzinfo=UTC).timestamp())
        checkpoints, start, today = replay.timeline(midnight)
        self.assertEqual(len(checkpoints), 30)
        self.assertEqual(checkpoints[-1], midnight)
        self.assertEqual(checkpoints[-2], midnight - 1)
        self.assertEqual(
            start, int(datetime(2026, 11, 29, 0, 0, 0, tzinfo=UTC).timestamp())
        )
        self.assertEqual(today.isoformat(), "2026-12-28")
        dates = [datetime.fromtimestamp(checkpoint, UTC).date() for checkpoint in checkpoints]
        self.assertEqual(len(set(dates)), 30)
        self.assertEqual(dates[-2].isoformat(), "2026-12-27")

    @unittest.skipUnless(hasattr(time, "tzset"), "time.tzset is unavailable on Windows")
    def test_timeline_is_independent_of_host_timezone(self):
        original = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "America/Los_Angeles"
            time.tzset()
            checkpoints, start, today = replay.timeline(NOW)
            self.assertEqual(
                checkpoints[0],
                int(datetime(2026, 11, 29, 23, 59, 59, tzinfo=UTC).timestamp()),
            )
            self.assertEqual(
                start, int(datetime(2026, 11, 29, 0, 0, 0, tzinfo=UTC).timestamp())
            )
            self.assertEqual(today.isoformat(), "2026-12-28")
        finally:
            if original is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = original
            time.tzset()

    def test_snapshot_is_opened_read_only_and_not_modified(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_db(Path(tmp) / "news.db", sample_stories(NOW)[:4])
            before = path.read_bytes()
            entries = sorted(item.name for item in path.parent.iterdir())
            calls = []
            real_connect = sqlite3.connect

            def record(*args, **kwargs):
                calls.append((args, kwargs))
                return real_connect(*args, **kwargs)

            with patch("patchcue.replay.sqlite3.connect", side_effect=record):
                loaded = replay.archive(path, NOW)
            self.assertEqual(len(loaded), 4)
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0][0][0].endswith("?mode=ro"))
            self.assertEqual(calls[0][1], {"uri": True})
            replay.replay(path, now=NOW)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(sorted(item.name for item in path.parent.iterdir()), entries)

    def test_invalid_snapshots_are_rejected_without_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / "missing.sqlite3"
            with self.assertRaises(Invalid):
                replay.replay(missing, now=NOW)
            self.assertFalse(missing.exists())

            wrong = write_db(
                root / "wrong.sqlite3", [make_story(1, NOW - 3600)], app_id=0
            )
            with self.assertRaises(Invalid):
                replay.archive(wrong, NOW)

            other = write_db(root / "other.sqlite3", app_id=123)
            with self.assertRaises(Invalid):
                replay.archive(other, NOW)

            no_archive = write_db(root / "no_archive.sqlite3", table=False)
            with self.assertRaises(Invalid):
                replay.archive(no_archive, NOW)

            corrupt = root / "corrupt.sqlite3"
            corrupt.write_bytes(b"not a SQLite database")
            with self.assertRaises(Invalid):
                replay.archive(corrupt, NOW)

            folder = root / "folder"
            folder.mkdir()
            with self.assertRaises(Invalid):
                replay.archive(folder, NOW)


class ReplayTimeline(unittest.TestCase):
    def test_first_observation_gate_excludes_late_and_unknown_rows(self):
        from patchcue.sidebar import Newsroom

        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "test.sqlite3"
            room = Newsroom(database)
            early = NOW - 4 * DAY
            room.write(articles=[make_story(300, early)], observed_at=early + 3 * DAY)
            with closing(sqlite3.connect(database)) as conn, conn:
                library.put(conn, [make_story(301, early)], observe=False)
            result = replay.replay(database, NOW, observed_only=True)
            self.assertEqual(result["observation"]["known_by_end"], 1)
            self.assertEqual(result["observation"]["unknown"], 1)
            self.assertEqual(result["profiles"]["science-0"]["articles"], 1)
            self.assertEqual(result["profiles"]["science-0"]["empty_days"], 29)
            publication = replay.replay(database, NOW)
            self.assertNotIn("observation", publication)
            self.assertGreater(publication["profiles"]["science-0"]["articles"], 1)

    def test_later_articles_do_not_leak_into_earlier_days(self):
        prefs = dict(DEFAULTS, topics=["science"], muted=[], keywords=[], explore=0)
        first, second = 1_800_000_000, 1_800_000_000 + DAY
        later = make_story(1, second, topic="science", source="quanta")
        result = replay.simulate([later], [first, second], prefs)
        self.assertEqual(result["days"], 2)
        self.assertEqual(result["empty_days"], 1)
        self.assertEqual(result["articles"], 1)
        self.assertEqual(result["first_seen"], 1)
        self.assertEqual(result["window_articles"], 1)
        self.assertEqual(result["distinct_events"], 1)
        self.assertEqual(result["repeated_event_rate"], 0.0)
        beyond = make_story(2, second + 1, topic="science", source="quanta")
        result = replay.simulate([beyond], [first, second], prefs)
        self.assertEqual(result["articles"], 0)
        self.assertEqual(result["empty_days"], 2)
        self.assertEqual(result["window_articles"], 0)
        self.assertEqual(result["distinct_events"], 0)
        self.assertEqual(result["selectable_supply"]["distinct_events"], 0)
        skewed = make_story(3, first + 300, topic="science", source="quanta")
        result = replay.simulate([skewed], [first, second], prefs)
        self.assertEqual(result["articles"], 1)
        self.assertEqual(result["empty_days"], 1)
        self.assertEqual(result["window_articles"], 1)
        self.assertEqual(result["distinct_events"], 1)

    def test_earliest_checkpoint_keeps_the_full_lookback_boundary(self):
        end_of_day = int(datetime(2026, 12, 28, 23, 59, 59, tzinfo=UTC).timestamp())
        checkpoints, start, _today = replay.timeline(end_of_day)
        story = make_story(
            1, checkpoints[0] - 7 * DAY, topic="science", source="quanta"
        )
        with tempfile.TemporaryDirectory() as tmp:
            db = write_db(Path(tmp) / "news.db", [story])
            loaded = replay.archive(db, end_of_day)
            self.assertEqual([item["id"] for item in loaded], [story["id"]])
            result = replay.replay(db, now=end_of_day)
            self.assertEqual(result["articles"], 0)
            self.assertEqual(result["publication_days"], 0)
            self.assertEqual(result["days_without_articles"], 30)
            self.assertEqual(result["missing_days"], 30)
            self.assertEqual(result["supply_days"], {"empty": 29, "sparse": 1, "ample": 0})
            self.assertEqual(result["windows"]["availability"]["start"], start)
            self.assertEqual(
                result["windows"]["profile_scope"]["start"], checkpoints[0] - 7 * DAY
            )
            self.assertEqual(result["windows"]["profile_scope"]["articles"], 1)
            self.assertEqual(result["windows"]["profile_scope"]["loaded_articles"], 1)
            self.assertEqual(
                result["windows"]["profile_scope"]["outside_profile_window_articles"], 0
            )
            self.assertEqual(result["lookback"]["articles"], 1)
            self.assertEqual(result["lookback"]["publication_days"], 1)
            self.assertEqual(result["lookback"]["sources"], ["quanta"])
            self.assertIn("quanta", result["availability"]["absent_from_window"])
            self.assertEqual(
                result["availability"]["absent_from_window"],
                result["availability"]["missing_sources"],
            )
            self.assertFalse(result["availability"]["preferences_read"])
            science = result["profiles"]["science-0"]
            self.assertEqual(science["articles"], 1)
            self.assertEqual(science["empty_days"], 29)
            self.assertEqual(science["strata"]["sparse"]["days"], 1)

    def test_lookback_and_availability_report_separate_windows(self):
        checkpoints, start, _today = replay.timeline(NOW)
        lookback_story = make_story(1, start - DAY, topic="science", source="quanta")
        window_story = make_story(2, start + 3600, topic="science", source="quanta")
        future_story = make_story(3, NOW + 1, topic="science", source="quanta")
        with tempfile.TemporaryDirectory() as tmp:
            db = write_db(
                Path(tmp) / "news.db", [lookback_story, window_story, future_story]
            )
            result = replay.replay(db, now=NOW)
            self.assertEqual(result["articles"], 1)
            self.assertEqual(result["publication_days"], 1)
            self.assertEqual(result["days_without_articles"], 29)
            self.assertEqual(result["lookback"]["articles"], 1)
            self.assertEqual(result["lookback"]["publication_days"], 1)
            self.assertEqual(result["lookback"]["sources"], ["quanta"])
            self.assertEqual(result["windows"]["profile_scope"]["articles"], 2)
            self.assertEqual(result["windows"]["profile_scope"]["loaded_articles"], 2)
            self.assertEqual(
                result["windows"]["profile_scope"]["outside_profile_window_articles"], 0
            )
            self.assertEqual(
                result["availability"]["sources"],
                {"quanta": {"articles": 1, "publication_days": 1}},
            )
            self.assertEqual(result["profiles"]["science-0"]["articles"], 2)
            self.assertEqual(
                result["windows"]["profile_scope"]["start"], checkpoints[0] - 7 * DAY
            )


class ReplaySupply(unittest.TestCase):
    def test_duplicate_events_count_once_toward_supply(self):
        prefs = dict(DEFAULTS, topics=["world"], muted=[], keywords=[], explore=0)
        at = NOW - 3600
        title = "Harbor lantern report 2026"
        rows = [
            make_story(1, at, topic="world", source="bbc", title=title),
            make_story(2, at, topic="world", source="dw", title=title),
        ] + [make_story(number, at, topic="world", source="bbc") for number in range(3, 7)]
        sparse = replay.simulate(rows, [NOW], prefs)
        self.assertEqual(sparse["articles"], 5)
        self.assertEqual(sparse["full_days"], 0)
        self.assertEqual(sparse["partial_days"], 1)
        self.assertEqual(sparse["window_articles"], 6)
        self.assertEqual(sparse["distinct_events"], 5)
        self.assertEqual(sparse["repeated_event_rate"], 0.1667)
        self.assertEqual(sparse["mean_distinct_events_per_day"], 5.0)
        self.assertEqual(sparse["strata"]["sparse"]["days"], 1)
        self.assertEqual(sparse["strata"]["sparse"]["distinct_events"], 5)
        self.assertEqual(sparse["strata"]["sparse"]["window_articles"], 6)
        self.assertEqual(sparse["strata"]["ample"]["days"], 0)
        distinct = rows[:1] + [
            make_story(number, at, topic="world", source="bbc") for number in range(3, 8)
        ]
        ample = replay.simulate(distinct, [NOW], prefs)
        self.assertEqual(ample["articles"], 6)
        self.assertEqual(ample["full_days"], 1)
        self.assertEqual(ample["window_articles"], 6)
        self.assertEqual(ample["distinct_events"], 6)
        self.assertEqual(ample["repeated_event_rate"], 0.0)
        self.assertEqual(ample["mean_distinct_events_per_day"], 6.0)
        self.assertEqual(ample["strata"]["sparse"]["days"], 0)
        self.assertEqual(ample["strata"]["ample"]["days"], 1)
        self.assertEqual(ample["selectable_supply"]["distinct_events"], 6)

    def test_repeated_event_supply_distinguishes_one_from_twenty_events(self):
        prefs = dict(DEFAULTS, topics=["world"], muted=[], keywords=[], explore=0)
        at = NOW - 3600
        same_title = [
            make_story(number, at, topic="world", source="bbc",
                       title="Harbor lantern report 2026")
            for number in range(1, 21)
        ]
        repeated = replay.simulate(same_title, [NOW], prefs)
        self.assertEqual(repeated["articles"], 1)
        self.assertEqual(repeated["strata"]["sparse"]["days"], 1)
        self.assertEqual(repeated["window_articles"], 20)
        self.assertEqual(repeated["distinct_events"], 1)
        self.assertEqual(repeated["repeated_event_rate"], 0.95)
        self.assertEqual(repeated["mean_distinct_events_per_day"], 1.0)
        distinct_stories = [
            make_story(number, at, topic="world", source="bbc")
            for number in range(1, 21)
        ]
        distinct = replay.simulate(distinct_stories, [NOW], prefs)
        self.assertEqual(distinct["articles"], 6)
        self.assertEqual(distinct["strata"]["ample"]["days"], 1)
        self.assertEqual(distinct["window_articles"], 20)
        self.assertEqual(distinct["distinct_events"], 20)
        self.assertEqual(distinct["repeated_event_rate"], 0.0)
        self.assertEqual(distinct["mean_distinct_events_per_day"], 20.0)

    def test_publishers_match_selector_units_not_feed_ids(self):
        prefs = dict(
            DEFAULTS, topics=["world", "economy"], muted=[], keywords=[], explore=0
        )
        at = NOW - 3600
        rows = [
            make_story(1, at, topic="world", source="bbc"),
            make_story(2, at, topic="world", source="bbc"),
            make_story(3, at, topic="economy", source="bbc-business"),
            make_story(4, at, topic="world", source="dw"),
        ]
        metrics = replay.simulate(rows, [NOW], prefs)
        self.assertEqual(metrics["articles"], 4)
        self.assertEqual(metrics["sources"], 3)
        self.assertEqual(metrics["publishers"], 2)
        self.assertEqual(metrics["top_publisher_share"], 0.75)
        self.assertEqual(metrics["top_two_publisher_share"], 1.0)
        self.assertEqual(metrics["publisher_hhi"], 0.625)

    def test_selectable_strata_exclude_muted_events(self):
        words = ("harbor", "lantern", "orchard", "meadow", "canyon", "quartz")
        stories = [
            make_story(number, NOW - 60, topic="world", source="bbc", title=words[number - 1])
            for number in range(1, 7)
        ]
        muted = dict(
            DEFAULTS, topics=["science"], muted=["world"], keywords=[], explore=0
        )
        result = replay.simulate(stories, [NOW], muted)
        self.assertEqual(result["empty_days"], 1)
        self.assertEqual(result["articles"], 0)
        self.assertEqual(result["strata"]["ample"]["days"], 1)
        self.assertEqual(result["strata"]["ample"]["empty_days"], 1)
        self.assertEqual(result["strata"]["ample"]["articles"], 0)
        self.assertEqual(result["strata"]["ample"]["distinct_events"], 6)
        self.assertEqual(result["selectable_strata"]["empty"]["days"], 1)
        self.assertEqual(result["selectable_strata"]["empty"]["empty_days"], 1)
        self.assertEqual(result["selectable_strata"]["empty"]["articles"], 0)
        self.assertEqual(result["selectable_strata"]["ample"]["days"], 0)
        self.assertEqual(result["selectable_supply"]["window_articles"], 0)
        self.assertEqual(result["selectable_supply"]["distinct_events"], 0)
        self.assertEqual(result["selectable_supply"]["repeated_event_rate"], 0.0)
        open_prefs = dict(
            DEFAULTS, topics=["world"], muted=[], keywords=[], explore=0
        )
        opened = replay.simulate(stories, [NOW], open_prefs)
        self.assertEqual(opened["articles"], 6)
        self.assertEqual(opened["selectable_strata"]["ample"]["days"], 1)
        self.assertEqual(opened["selectable_strata"]["empty"]["days"], 0)
        self.assertEqual(opened["selectable_supply"]["distinct_events"], 6)

    def test_keyword_matches_are_counted_without_exploration(self):
        prefs = dict(
            DEFAULTS, topics=["science", "climate"], muted=["economy"],
            keywords=["telescope"], explore=0,
        )
        at = NOW - 3600
        matched = make_story(
            1, at, topic="culture", source="guardian-culture",
            summary="A new telescope begins observing.",
        )
        metrics = replay.simulate([matched], [NOW], prefs)
        self.assertEqual(metrics["articles"], 1)
        self.assertEqual(metrics["keyword_matches"], 1)
        self.assertEqual(metrics["exploration"], 0)
        self.assertEqual(metrics["sources"], 1)
        self.assertEqual(metrics["publishers"], 1)
        self.assertEqual(metrics["top_publisher_share"], 1.0)
        plain = make_story(
            2, at, topic="culture", source="guardian-culture",
            summary="A new observatory begins operating.",
        )
        metrics = replay.simulate([plain], [NOW], prefs)
        self.assertEqual(metrics["articles"], 0)
        self.assertEqual(metrics["keyword_matches"], 0)
        self.assertEqual(metrics["publishers"], 0)

    def test_empty_snapshot_records_the_availability_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = write_db(Path(tmp) / "news.db")
            result = replay.replay(db, now=NOW)
            self.assertEqual(result["days"], 30)
            self.assertEqual(result["articles"], 0)
            self.assertEqual(result["publication_days"], 0)
            self.assertEqual(result["days_without_articles"], 30)
            self.assertEqual(result["missing_days"], 30)
            self.assertEqual(result["supply_days"], {"empty": 30, "sparse": 0, "ample": 0})
            self.assertEqual(result["supply"]["distinct_events"], 0)
            self.assertEqual(result["supply"]["repeated_event_rate"], 0.0)
            self.assertEqual(result["lookback"]["articles"], 0)
            self.assertEqual(result["lookback"]["sources"], [])
            self.assertEqual(result["windows"]["profile_scope"]["articles"], 0)
            self.assertEqual(result["availability"]["sources"], {})
            self.assertEqual(result["availability"]["publishers"], {})
            self.assertEqual(
                result["availability"]["publisher_concentration"],
                {
                    "publishers": 0,
                    "top_publisher_share": 0.0,
                    "top_two_publisher_share": 0.0,
                    "publisher_hhi": 0.0,
                },
            )
            self.assertEqual(set(result["availability"]["absent_from_window"]), set(FEEDS))
            self.assertEqual(
                result["availability"]["missing_sources"],
                result["availability"]["absent_from_window"],
            )
            self.assertFalse(result["availability"]["preferences_read"])
            for metrics in result["profiles"].values():
                self.assertEqual(metrics["days"], 30)
                self.assertEqual(metrics["empty_days"], 30)
                self.assertEqual(metrics["articles"], 0)
                self.assertEqual(metrics["publishers"], 0)
                self.assertEqual(metrics["repeated_event_rate"], 0.0)
                self.assertEqual(metrics["strata"]["empty"]["days"], 30)
                self.assertEqual(metrics["selectable_strata"]["empty"]["days"], 30)


class ReplayGrid(unittest.TestCase):
    def test_grid_is_deterministic_and_fully_stratified(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = write_db(Path(tmp) / "news.db", sample_stories(NOW))
            first = replay.replay(db, now=NOW)
            second = replay.replay(db, now=NOW)
            self.assertEqual(first, second)
            self.assertEqual(
                json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True)
            )
            self.assertEqual(first["days"], 30)
            self.assertEqual(first["articles"], 46)
            self.assertEqual(first["publication_days"], 23)
            self.assertEqual(first["days_without_articles"], 7)
            self.assertEqual(first["missing_days"], 7)
            self.assertEqual(first["supply_days"], {"empty": 1, "sparse": 10, "ample": 19})
            self.assertEqual(first["lookback"]["articles"], 0)
            self.assertEqual(first["lookback"]["publication_days"], 0)
            self.assertEqual(first["windows"]["profile_scope"]["articles"], 46)
            self.assertEqual(first["windows"]["profile_scope"]["loaded_articles"], 46)
            self.assertEqual(
                first["windows"]["profile_scope"]["outside_profile_window_articles"], 0
            )
            self.assertEqual(first["supply"]["distinct_events"],
                             first["profiles"]["culture-0"]["distinct_events"])
            self.assertEqual(first["supply"]["repeated_event_rate"],
                             first["profiles"]["culture-0"]["repeated_event_rate"])
            self.assertIn("snapshot", first["caveat"].lower())
            self.assertIn("lookback", first["caveat"].lower())
            self.assertIn("utc", first["caveat"].lower())
            self.assertIn("news_state", first["caveat"])
            self.assertIn("overlapping", first["sampling_caveat"].lower())
            self.assertIn("autocorrelated", first["sampling_caveat"].lower())
            self.assertIn("directional", first["sampling_caveat"].lower())
            self.assertIn("raw archive", first["supply_definition"]["basis"])
            self.assertIn("mutes", first["selectable_supply_definition"]["basis"])
            availability = first["availability"]
            self.assertTrue(availability["snapshot_only"])
            self.assertFalse(availability["preferences_read"])
            self.assertEqual(
                {name: item["articles"] for name, item in availability["publishers"].items()},
                ROTATION_PUBLISHERS,
            )
            self.assertEqual(
                availability["publisher_concentration"],
                {
                    "publishers": 5,
                    "top_publisher_share": 0.3913,
                    "top_two_publisher_share": 0.6304,
                    "publisher_hhi": 0.2571,
                },
            )
            self.assertEqual(
                sum(item["articles"] for item in availability["sources"].values()),
                first["articles"],
            )
            self.assertEqual(
                sum(item["articles"] for item in availability["publishers"].values()),
                first["articles"],
            )
            self.assertEqual(
                set(availability["absent_from_window"]),
                set(FEEDS) - set(ROTATION_SOURCES),
            )
            self.assertEqual(availability["missing_sources"],
                             availability["absent_from_window"])
            expected = {f"{name}-{level}" for name in replay.PROFILES for level in range(4)}
            self.assertEqual(set(first["profiles"]), expected)
            for name, metrics in first["profiles"].items():
                with self.subTest(profile=name):
                    level = int(name.rsplit("-", 1)[1])
                    self.assertEqual(metrics["days"], 30)
                    self.assertEqual(set(metrics["strata"]), set(replay.STRATA))
                    self.assertEqual(set(metrics["selectable_strata"]), set(replay.STRATA))
                    self.assertEqual(
                        sum(item["days"] for item in metrics["strata"].values()), 30
                    )
                    self.assertEqual(
                        sum(item["days"] for item in metrics["selectable_strata"].values()),
                        30,
                    )
                    self.assertEqual(
                        metrics["empty_days"] + metrics["full_days"] + metrics["partial_days"],
                        30,
                    )
                    self.assertEqual(
                        metrics["articles"], metrics["first_seen"] + metrics["repeated_unread"]
                    )
                    for field in replay.STAT_FIELDS:
                        self.assertEqual(
                            sum(item[field] for item in metrics["strata"].values()),
                            metrics[field],
                            field,
                        )
                    for field in replay.ISSUE_FIELDS:
                        self.assertEqual(
                            sum(item[field] for item in metrics["selectable_strata"].values()),
                            metrics[field],
                            field,
                        )
                    for field in replay.SUPPLY_FIELDS:
                        self.assertEqual(
                            sum(item[field] for item in metrics["selectable_strata"].values()),
                            metrics["selectable_supply"][field],
                            field,
                        )
                    self.assertEqual(
                        metrics["selectable_supply"]["repeated_event_rate"],
                        round(
                            (
                                metrics["selectable_supply"]["window_articles"]
                                - metrics["selectable_supply"]["distinct_events"]
                            )
                            / metrics["selectable_supply"]["window_articles"],
                            4,
                        )
                        if metrics["selectable_supply"]["window_articles"]
                        else 0.0,
                    )
                    self.assertLessEqual(metrics["exploration"], level * 30)
                    if level == 0:
                        self.assertEqual(metrics["exploration"], 0)
                    self.assertGreater(metrics["articles"], 0)
                    self.assertGreater(metrics["publishers"], 0)
                    self.assertLessEqual(metrics["publishers"], metrics["sources"])
                    self.assertGreaterEqual(metrics["top_publisher_share"], 0.0)
                    self.assertLessEqual(metrics["top_publisher_share"], 1.0)
                    self.assertGreaterEqual(metrics["top_two_publisher_share"],
                                            metrics["top_publisher_share"])
                    self.assertGreaterEqual(metrics["publisher_hhi"], 0.0)
                    self.assertLessEqual(metrics["publisher_hhi"], 1.0)
                    self.assertGreaterEqual(metrics["repeated_event_rate"], 0.0)
                    self.assertLessEqual(metrics["repeated_event_rate"], 1.0)
                    self.assertGreater(metrics["mean_distinct_events_per_day"], 0.0)

    def test_future_articles_never_change_the_replay(self):
        stories = sample_stories(NOW)
        future = [
            make_story(901, NOW + 1, topic="science", source="quanta"),
            make_story(902, NOW + DAY, topic="world", source="bbc"),
            make_story(903, NOW + 3600, topic="culture", source="guardian-culture"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            first = replay.replay(
                write_db(Path(tmp) / "plain.db", stories), now=NOW
            )
            second = replay.replay(
                write_db(Path(tmp) / "future.db", stories + future), now=NOW
            )
            self.assertEqual(first, second)
            self.assertEqual(first["articles"], 46)
            self.assertEqual(first["lookback"]["articles"], 0)


if __name__ == "__main__":
    unittest.main()
