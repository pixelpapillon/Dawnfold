"""Simulated 30-day selector regression suite using only local synthetic data."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import UTC, datetime, time as clock, timedelta
from pathlib import Path
from unittest.mock import patch

from patchcue import activity, library
from patchcue.core import DAY, Invalid
from patchcue.news import (
    DEFAULT_FEEDS,
    FEEDS,
    ISSUE_SIZE,
    TOPICS,
    group_stories,
    publisher,
    select_issue,
)
from patchcue.replay import PROFILES, STAT_FIELDS, STRATA, archive, replay, simulate
from patchcue.sidebar import DEFAULTS, NEWS_DB_ID, preferences


NOW = int(datetime(2027, 1, 15, 12, 0, tzinfo=UTC).timestamp())
SCALAR_FIELDS = (
    *STAT_FIELDS,
    "topics", "sources", "publishers", "top_publisher_share",
    "top_two_publisher_share", "publisher_hhi", "repeated_event_rate",
    "mean_distinct_events_per_day",
)


def metric_values(**values):
    result = dict.fromkeys(SCALAR_FIELDS, 0)
    result.update(dict.fromkeys((
        "top_publisher_share", "top_two_publisher_share", "publisher_hhi",
        "repeated_event_rate", "mean_distinct_events_per_day",
    ), 0.0))
    result.update(values)
    return result


def scalar_metrics(metrics):
    return {field: metrics[field] for field in SCALAR_FIELDS}


SUBJECTS = (
    "Harbor authority",
    "Regional court",
    "Research institute",
    "City council",
    "Power utility",
    "School board",
    "Health ministry",
    "Farm cooperative",
    "Rail operator",
    "Heritage trust",
    "Library district",
    "Water agency",
    "Planning commission",
)
ACTIONS = (
    "approves revised ferry schedule",
    "reviews coastal water permit",
    "publishes annual climate survey",
    "opens restored bronze gallery",
    "extends weekend night bus route",
    "tests solid state battery",
    "maps shoreline erosion risk",
    "audits winter housing repairs",
    "plans rooftop solar project",
    "studies deep ocean vents",
    "restores riverside picture house",
    "launches mobile reading room",
    "checks suspension bridge safety",
    "trains rural clinic nurses",
    "backs regional market reform",
    "funds observatory camera upgrade",
    "drafts industrial waste rules",
    "holds second public hearing",
    "starts old growth tree census",
    "joins global weather network",
    "builds tidal flood barrier",
    "counts migrating shore birds",
    "opens community makerspace",
)
PLACES = (
    "Northport",
    "Eastvale",
    "Lakeside",
    "Riverton",
    "Highfield",
    "Westmere",
    "Clearwater",
    "Kingsbury",
    "Stonebridge",
    "Fairhaven",
    "Maplewood",
    "Redcliff",
    "Springdale",
    "Brookmere",
    "Oakridge",
    "Silverton",
    "Harborview",
    "Millbrook",
    "Cedar Falls",
    "Pinehurst",
)
TOPIC_CYCLE = (
    "world",
    "economy",
    "technology",
    "science",
    "climate",
    "culture",
    "society",
)


def sid(n):
    return f"{n:024x}"


def headline(n):
    return (
        f"{SUBJECTS[n % len(SUBJECTS)]} {ACTIONS[n % len(ACTIONS)]} "
        f"in {PLACES[n % len(PLACES)]}"
    )


def story(n, topic, at, *, source="bbc", title=None, summary=""):
    return {
        "id": sid(n),
        "title": headline(n) if title is None else title,
        "url": f"https://example.test/{sid(n)}",
        "summary": summary,
        "at": at,
        "source": source,
        "topics": [topic] if isinstance(topic, str) else list(topic),
        "kind": "article",
    }


def checkpoints_for(now):
    today = datetime.fromtimestamp(now, UTC).date()
    return [
        int(datetime.combine(
            today - timedelta(days=offset), clock.max, tzinfo=UTC).timestamp())
        for offset in range(29, 0, -1)
    ] + [now]


def write_archive(path, stories):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
        library.initialize(conn)
        library.put(conn, stories)


def full_supply_stories():
    today = datetime.fromtimestamp(NOW, UTC).date()
    feeds = list(DEFAULT_FEEDS)
    stories = []
    n = 1
    for offset in range(30):
        day_at = int(datetime.combine(
            today - timedelta(days=offset), clock(8, 0), tzinfo=UTC).timestamp())
        for slot in range(21):
            stories.append(story(
                n,
                TOPIC_CYCLE[slot % len(TOPIC_CYCLE)],
                day_at + slot * 120,
                source=feeds[(offset * 21 + slot) % len(feeds)],
            ))
            n += 1
    return stories


class ArchiveAndReplayTests(unittest.TestCase):
    def test_archive_enforces_identity_source_window_and_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            unrelated = Path(tmp) / "unrelated.sqlite3"
            with closing(sqlite3.connect(unrelated)) as conn:
                conn.execute("CREATE TABLE notes (text TEXT)")
            with self.assertRaises(Invalid):
                archive(unrelated, NOW)

            path = Path(tmp) / "news.sqlite3"
            end = NOW
            stories = [
                story(1, "world", end - 36 * DAY + 1, source="bbc",
                      title="Harbor authority approves winter ferry timetable"),
                story(2, "science", end, source="quanta",
                      title="Telescope reveals icy plume above southern moon"),
                story(3, "world", end - 38 * DAY, source="bbc",
                      title="Regional court reviews coastal water permit"),
                story(4, "world", end + 1, source="bbc",
                      title="Future planning commission clears market reform"),
                story(5, "culture", end - 100, source="gcores",
                      title="Museum trust opens restored bronze gallery"),
                story(6, "world", end - 200, source="unknown-feed",
                      title="City council extends night bus route"),
                story(7, "economy", end - 5 * DAY, source="dw",
                      title="Central bank holds interest rates steady"),
                story(8, "technology", end - 2 * DAY, source="ars",
                      title="Open compiler reaches stable release milestone"),
                story(9, "world", end - 38 * DAY - 1, source="bbc",
                      title="Planning commission reviews regional transit plan"),
            ]
            write_archive(path, stories)
            result = archive(path, end)
            self.assertEqual(
                [item["id"] for item in result],
                [sid(3), sid(1), sid(7), sid(8), sid(2)],
            )
            self.assertEqual(result[0], stories[2])
            self.assertEqual(result[-1], stories[1])

    def test_replay_grid_matches_30_day_window_and_profile_levels(self):
        today = datetime.fromtimestamp(NOW, UTC).date()
        feeds = list(FEEDS)
        stories = []
        for offset in range(30):
            at = int(datetime.combine(
                today - timedelta(days=offset), clock(10, 0), tzinfo=UTC).timestamp())
            stories.append(story(
                100 + offset,
                TOPIC_CYCLE[offset % len(TOPIC_CYCLE)],
                at,
                source=feeds[offset % len(feeds)],
            ))
        stories.append(story(
            200, "science", NOW - 1800, source="quanta",
            title="Telescope spots icy plume on distant moon",
        ))
        stories.append(story(
            201, "world",
            int(datetime.combine(
                today - timedelta(days=31), clock(10, 0), tzinfo=UTC).timestamp()),
            source="bbc", title="Harbor archive preserves old ferry timetable",
        ))
        stories.append(story(
            202, "world",
            int(datetime.combine(
                today - timedelta(days=37), clock(10, 0), tzinfo=UTC).timestamp()),
            source="bbc", title="Regional archive digitizes coastal survey",
        ))
        stories.append(story(
            203, "science", NOW + DAY, source="quanta",
            title="Future observatory schedules mirror launch",
        ))
        stories.append(story(
            204, "culture",
            int(datetime.combine(
                today - timedelta(days=3), clock(10, 0), tzinfo=UTC).timestamp()),
            source="gcores", title="Museum trust restores riverside theatre",
        ))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            write_archive(path, stories)
            result = replay(path, now=NOW)
        self.assertEqual(result["days"], 30)
        self.assertEqual(result["timezone"], "UTC")
        self.assertEqual(result["articles"], 31)
        self.assertEqual(result["publication_days"], 30)
        self.assertEqual(result["days_without_articles"], 0)
        self.assertEqual(result["lookback"]["articles"], 1)
        self.assertEqual(result["lookback"]["publication_days"], 1)
        self.assertEqual(result["lookback"]["sources"], ["bbc"])
        self.assertEqual(result["windows"]["profile_scope"]["articles"], 32)
        self.assertEqual(result["windows"]["profile_scope"]["loaded_articles"], 33)
        self.assertEqual(
            result["windows"]["profile_scope"]["outside_profile_window_articles"], 1
        )
        self.assertEqual(sum(result["supply_days"].values()), 30)
        expected_keys = {f"{label}-{level}" for label in PROFILES for level in range(4)}
        self.assertEqual(set(result["profiles"]), expected_keys)
        self.assertEqual(len(result["profiles"]), 12)
        for key, counts in result["profiles"].items():
            level = int(key.rsplit("-", 1)[1])
            self.assertEqual(counts["days"], 30, key)
            self.assertGreaterEqual(counts["exploration"], 0, key)
            self.assertLessEqual(counts["exploration"], level * 30, key)
            self.assertLessEqual(counts["articles"], 30 * ISSUE_SIZE, key)
            self.assertLessEqual(counts["keyword_matches"], counts["articles"], key)
            self.assertLessEqual(counts["repeated_unread"], counts["articles"], key)
            self.assertEqual(
                counts["first_seen"] + counts["repeated_unread"], counts["articles"], key
            )
            self.assertEqual(
                counts["empty_days"] + counts["full_days"] + counts["partial_days"],
                30,
                key,
            )
            self.assertLessEqual(counts["topics"], len(TOPICS), key)
            self.assertLessEqual(counts["sources"], len(FEEDS), key)
            self.assertLessEqual(counts["publishers"], counts["sources"], key)
            if level == 0:
                self.assertEqual(counts["exploration"], 0, key)
        self.assertTrue(any(counts["articles"] for counts in result["profiles"].values()))

    def test_replay_full_supply_all_profiles_and_levels(self):
        stories = full_supply_stories()
        self.assertEqual(len(stories), 630)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            write_archive(path, stories)
            result = replay(path, now=NOW)
        self.assertEqual(result["days"], 30)
        self.assertEqual(result["articles"], 630)
        self.assertEqual(result["publication_days"], 30)
        expected_keys = {f"{label}-{level}" for label in PROFILES for level in range(4)}
        self.assertEqual(set(result["profiles"]), expected_keys)
        for label in PROFILES:
            for level in range(4):
                key = f"{label}-{level}"
                with self.subTest(profile=key):
                    counts = result["profiles"][key]
                    self.assertEqual(counts["days"], 30)
                    self.assertEqual(counts["full_days"], 30)
                    self.assertEqual(counts["empty_days"], 0)
                    self.assertEqual(counts["articles"], 180)
                    self.assertEqual(counts["exploration"], 30 * level)
                    self.assertEqual(counts["keyword_matches"], 0)
                    self.assertLessEqual(counts["topics"], 6)
                    self.assertGreaterEqual(counts["sources"], 2)
                    self.assertGreaterEqual(counts["repeated_unread"], 0)
                    self.assertLessEqual(counts["repeated_unread"], counts["articles"])
                    if level == 0:
                        self.assertEqual(counts["topics"], len(set(PROFILES[label][0]) | {"world"}))
                    elif level == 1:
                        self.assertGreaterEqual(counts["topics"], 3)
                    else:
                        self.assertGreaterEqual(counts["topics"], 4)

    def test_replay_empty_archive_is_silent(self):
        empty_stratum = metric_values()
        used_empty = metric_values(days=30, empty_days=30)
        empty_profile = {
            **used_empty,
            "strata": {
                name: dict(used_empty if name == "empty" else empty_stratum)
                for name in STRATA
            },
            "selectable_strata": {
                name: dict(used_empty if name == "empty" else empty_stratum)
                for name in STRATA
            },
            "selectable_supply": {
                "window_articles": 0,
                "distinct_events": 0,
                "repeated_event_rate": 0.0,
                "mean_distinct_events_per_day": 0.0,
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            write_archive(path, [])
            self.assertEqual(archive(path, NOW), [])
            result = replay(path, now=NOW)
        self.assertEqual(result["days"], 30)
        self.assertEqual(result["timezone"], "UTC")
        self.assertEqual(result["articles"], 0)
        self.assertEqual(result["publication_days"], 0)
        self.assertEqual(result["days_without_articles"], 30)
        self.assertEqual(result["missing_days"], 30)
        self.assertEqual(result["supply_days"], {"empty": 30, "sparse": 0, "ample": 0})
        self.assertEqual(result["supply"], {
            "window_articles": 0,
            "distinct_events": 0,
            "repeated_event_rate": 0.0,
            "mean_distinct_events_per_day": 0.0,
        })
        self.assertEqual(result["lookback"]["articles"], 0)
        self.assertEqual(result["lookback"]["publication_days"], 0)
        self.assertEqual(result["lookback"]["sources"], [])
        self.assertEqual(result["windows"]["profile_scope"]["articles"], 0)
        self.assertEqual(result["windows"]["profile_scope"]["loaded_articles"], 0)
        self.assertEqual(
            result["windows"]["profile_scope"]["outside_profile_window_articles"], 0
        )
        self.assertEqual(result["availability"]["sources"], {})
        self.assertEqual(result["availability"]["publishers"], {})
        self.assertEqual(result["availability"]["publisher_concentration"], {
            "publishers": 0,
            "top_publisher_share": 0.0,
            "top_two_publisher_share": 0.0,
            "publisher_hhi": 0.0,
        })
        self.assertEqual(set(result["availability"]["absent_from_window"]), set(FEEDS))
        self.assertEqual(
            result["availability"]["missing_sources"],
            result["availability"]["absent_from_window"],
        )
        self.assertFalse(result["availability"]["preferences_read"])
        self.assertEqual(
            result["profiles"],
            {
                f"{label}-{level}": empty_profile
                for label in PROFILES
                for level in range(4)
            },
        )

    def test_replay_never_uses_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            write_archive(path, [story(1, "science", NOW - 60, source="quanta")])
            with (
                patch("socket.socket.connect",
                      side_effect=AssertionError("network access")),
                patch("urllib.request.urlopen",
                      side_effect=AssertionError("network access")),
            ):
                result = replay(path, now=NOW)
        self.assertEqual(result["days"], 30)
        self.assertTrue(result["profiles"])


class SimulateTests(unittest.TestCase):
    def test_thirty_day_sparse_supply_counts_repeats_and_empty_days(self):
        today = datetime.fromtimestamp(NOW, UTC).date()
        base = int(datetime.combine(
            today - timedelta(days=2), clock(10, 0), tzinfo=UTC).timestamp())
        stories = [
            story(n, "science", base + (8 - n) * 60, source="bbc")
            for n in range(1, 9)
        ]
        prefs = dict(DEFAULTS, topics=["science"], muted=[], explore=0)
        result = simulate(stories, checkpoints_for(NOW), prefs)
        self.assertEqual(scalar_metrics(result), metric_values(
            days=30, empty_days=27, full_days=1, partial_days=2, articles=13,
            first_seen=8, repeated_unread=5, window_articles=24,
            distinct_events=24, topics=1, sources=1, publishers=1,
            top_publisher_share=1.0, top_two_publisher_share=1.0,
            publisher_hhi=1.0, mean_distinct_events_per_day=0.8,
        ))
        self.assertEqual(scalar_metrics(result["strata"]["ample"]), metric_values(
            days=3, full_days=1, partial_days=2, articles=13, first_seen=8,
            repeated_unread=5, window_articles=24, distinct_events=24,
            topics=1, sources=1, publishers=1, top_publisher_share=1.0,
            top_two_publisher_share=1.0, publisher_hhi=1.0,
            mean_distinct_events_per_day=8.0,
        ))
        self.assertEqual(
            scalar_metrics(result["strata"]["empty"]),
            metric_values(days=27, empty_days=27),
        )
        self.assertEqual(scalar_metrics(result["strata"]["sparse"]), metric_values())
        self.assertEqual(result["selectable_supply"], {
            "window_articles": 15,
            "distinct_events": 15,
            "repeated_event_rate": 0.0,
            "mean_distinct_events_per_day": 0.5,
        })
        self.assertEqual(
            scalar_metrics(result["selectable_strata"]["ample"]),
            metric_values(
                days=1, full_days=1, articles=6, first_seen=6,
                window_articles=8, distinct_events=8, topics=1, sources=1,
                publishers=1, top_publisher_share=1.0,
                top_two_publisher_share=1.0, publisher_hhi=1.0,
                mean_distinct_events_per_day=8.0,
            ),
        )
        self.assertEqual(
            scalar_metrics(result["selectable_strata"]["sparse"]),
            metric_values(
                days=2, partial_days=2, articles=7, first_seen=2,
                repeated_unread=5, window_articles=7, distinct_events=7,
                topics=1, sources=1, publishers=1, top_publisher_share=1.0,
                top_two_publisher_share=1.0, publisher_hhi=1.0,
                mean_distinct_events_per_day=3.5,
            ),
        )
        self.assertEqual(
            scalar_metrics(result["selectable_strata"]["empty"]),
            metric_values(days=27, empty_days=27),
        )

    def test_sparse_supply_all_levels_underfill_without_inventing_items(self):
        stories = [
            story(1, "science", NOW - 60, source="quanta",
                  title="Telescope finds water ice near lunar pole"),
            story(2, "technology", NOW - 120, source="ars",
                  title="Open compiler reaches stable release milestone"),
            story(3, "culture", NOW - 180, source="smithsonian",
                  title="Heritage trust opens restored bronze gallery"),
        ]
        # level: (empty_days, articles, exploration, topics, sources)
        expected = [
            (1, 1, 0, 1, 1),
            (0, 3, 2, 3, 3),
            (1, 3, 2, 3, 3),
            (1, 3, 2, 3, 3),
        ]
        for level, values in enumerate(expected):
            empty_days, articles, exploration, topics, sources = values
            with self.subTest(level=level):
                prefs = dict(DEFAULTS, topics=["science"], muted=[], explore=level)
                result = simulate(stories, [NOW, NOW + DAY], prefs)
                self.assertEqual(scalar_metrics(result), metric_values(
                    days=2, empty_days=empty_days,
                    partial_days=2 - empty_days, articles=articles,
                    first_seen=articles, exploration=exploration,
                    window_articles=6, distinct_events=6,
                    topics=topics, sources=sources, publishers=sources,
                    top_publisher_share=1.0 if topics == 1 else 0.3333,
                    top_two_publisher_share=1.0 if topics == 1 else 0.6667,
                    publisher_hhi=1.0 if topics == 1 else 0.3333,
                    mean_distinct_events_per_day=3.0,
                ))
                self.assertEqual(result["strata"]["sparse"]["days"], 2)
                self.assertEqual(result["strata"]["empty"]["days"], 0)
                self.assertEqual(result["strata"]["ample"]["days"], 0)
                selectable_windows = (5, 4, 3, 3)[level]
                self.assertEqual(result["selectable_supply"], {
                    "window_articles": selectable_windows,
                    "distinct_events": selectable_windows,
                    "repeated_event_rate": 0.0,
                    "mean_distinct_events_per_day": selectable_windows / 2,
                })
                self.assertEqual(
                    result["selectable_strata"]["sparse"]["days"],
                    (2, 2, 1, 1)[level],
                )
                self.assertEqual(
                    result["selectable_strata"]["empty"]["days"],
                    (0, 0, 1, 1)[level],
                )

    def test_simulate_passes_context_and_keeps_muted_context_out(self):
        stories = [
            story(1, "science", NOW - 60, source="quanta"),
            story(2, "technology", NOW - 120, source="ars"),
        ]
        context = {"recent": {"technology": "Atlas"}, "recurring": []}
        prefs = dict(DEFAULTS, topics=["science"], muted=[], explore=0)
        result = simulate(stories, [NOW, NOW + DAY], prefs, context=context)
        self.assertEqual(scalar_metrics(result), metric_values(
            days=2, empty_days=1, partial_days=1, articles=2, first_seen=2,
            window_articles=4, distinct_events=4, topics=2, sources=2,
            publishers=2, top_publisher_share=0.5,
            top_two_publisher_share=1.0, publisher_hhi=0.5,
            mean_distinct_events_per_day=2.0,
        ))
        muted = dict(prefs, muted=["technology"])
        result = simulate(stories, [NOW], muted, context=context)
        self.assertEqual(scalar_metrics(result), metric_values(
            days=1, partial_days=1, articles=1, first_seen=1,
            window_articles=2, distinct_events=2, topics=1, sources=1,
            publishers=1, top_publisher_share=1.0,
            top_two_publisher_share=1.0, publisher_hhi=1.0,
            mean_distinct_events_per_day=2.0,
        ))
        self.assertEqual(result["strata"]["sparse"]["distinct_events"], 2)
        self.assertEqual(result["selectable_supply"]["distinct_events"], 1)

    def test_keyword_reservation_and_counter(self):
        stories = [
            story(n, "science", NOW - n * 60, source="quanta")
            for n in range(1, 8)
        ]
        stories.append(story(
            20, "science", NOW - 5 * DAY, source="smithsonian",
            title="Telescope spots distant water plume",
        ))
        prefs = dict(DEFAULTS, topics=["science"], muted=[], keywords=["telescope"],
                     explore=0)
        issue = select_issue(stories, prefs, set(), NOW)
        self.assertEqual(len(issue), 6)
        self.assertEqual(issue[0]["id"], sid(20))
        self.assertEqual(issue[0]["reason"], "keyword")
        self.assertEqual(issue[0]["keyword"], "telescope")
        self.assertEqual(sum(item["reason"] == "follow" for item in issue), 5)
        result = simulate(stories, [NOW], prefs)
        self.assertEqual(scalar_metrics(result), metric_values(
            days=1, full_days=1, articles=6, first_seen=6,
            keyword_matches=1, window_articles=8, distinct_events=8,
            topics=1, sources=2, publishers=2, top_publisher_share=0.8333,
            top_two_publisher_share=1.0, publisher_hhi=0.7222,
            mean_distinct_events_per_day=8.0,
        ))

    def test_simulate_candidate_window_is_trailing_seven_days(self):
        prefs = dict(DEFAULTS, topics=["science"], muted=[], explore=0)
        stories = [
            story(1, "science", NOW, source="quanta"),
            story(2, "science", NOW - 7 * DAY, source="quanta"),
            story(3, "science", NOW - 7 * DAY - 1, source="quanta"),
            story(4, "science", NOW + 1, source="quanta"),
            story(5, "science", NOW + 300, source="quanta"),
        ]
        result = simulate(stories, [NOW], prefs)
        self.assertEqual(scalar_metrics(result), metric_values(
            days=1, partial_days=1, articles=2, first_seen=2,
            window_articles=2, distinct_events=2, topics=1, sources=1,
            publishers=1, top_publisher_share=1.0,
            top_two_publisher_share=1.0, publisher_hhi=1.0,
            mean_distinct_events_per_day=2.0,
        ))
        self.assertEqual(result["strata"]["sparse"]["days"], 1)

    def test_simulate_guards_reject_repeated_muted_and_excess_issues(self):
        prefs = dict(DEFAULTS, topics=["science"], muted=["world"], explore=1)
        first = story(1, "science", NOW - 60)
        second = story(2, "science", NOW - 120)
        article = dict(first, topic="science", reason="follow")
        cases = [
            ("duplicate", [article, article]),
            ("excess", [
                dict(story(n, "science", NOW - n * 60), topic="science", reason="follow")
                for n in range(1, 8)
            ]),
            ("muted", [dict(story(9, "world", NOW - 60), topic="world", reason="follow")]),
            ("explore_budget", [
                dict(article, reason="explore"),
                dict(second, topic="science", reason="explore"),
            ]),
        ]
        for name, issue in cases:
            with (
                self.subTest(case=name),
                patch("patchcue.replay.select_issue", return_value=issue),
                self.assertRaises(AssertionError),
            ):
                simulate([first, second], [NOW], prefs)
        with (
            patch(
                "patchcue.replay.select_issue",
                side_effect=[[article], [article]],
            ),
            self.assertRaises(AssertionError),
        ):
            simulate([first, second], [NOW, NOW + DAY], prefs)


class SelectionRegressionTests(unittest.TestCase):
    def test_exploration_levels_positions_and_discovery_types(self):
        stories = [
            story(n, "science", NOW - n * 60, source="quanta")
            for n in range(1, 9)
        ]
        stories += [
            story(n, "technology", NOW - n * 60, source="ars")
            for n in (11, 12, 13)
        ]
        stories.append(story(
            14, "climate", NOW - 14 * 60, source="guardian-environment"))
        stories += [
            story(n, "culture", NOW - n * 60, source="smithsonian")
            for n in (21, 22)
        ]
        for level in range(4):
            with self.subTest(level=level):
                prefs = dict(DEFAULTS, topics=["science"], muted=[], explore=level)
                issue = select_issue(stories, prefs, set(), NOW)
                explored = [item for item in issue if item["reason"] == "explore"]
                self.assertEqual(len(issue), 6)
                self.assertEqual(len(explored), level)
                self.assertTrue(all(
                    item["reason"] == "follow"
                    for item in issue
                    if item["reason"] != "explore"
                ))
                if level == 0:
                    continue
                self.assertEqual(issue[2]["reason"], "explore")
                self.assertEqual(issue[2]["discovery"], "adjacent")
                self.assertEqual(issue[2]["via"], "science")
                if level == 1:
                    continue
                self.assertEqual(issue[4]["reason"], "explore")
                self.assertEqual(issue[4]["discovery"], "outside")
                self.assertEqual(issue[4]["topic"], "culture")
                self.assertNotIn("via", issue[4])
                if level == 2:
                    continue
                self.assertEqual(issue[5]["reason"], "explore")
                self.assertEqual(issue[5]["discovery"], "adjacent")
                self.assertEqual(issue[5]["via"], "science")
                self.assertIn(issue[5]["topic"], {"technology", "climate"})

    def test_candidate_window_includes_seven_days_and_small_clock_skew(self):
        prefs = dict(DEFAULTS, topics=["science"], muted=[], explore=0)
        stories = [
            story(1, "science", NOW, source="quanta"),
            story(2, "science", NOW - 7 * DAY, source="quanta"),
            story(3, "science", NOW - 7 * DAY - 1, source="quanta"),
            story(4, "science", NOW + 300, source="quanta"),
            story(5, "science", NOW + 301, source="quanta"),
        ]
        issue = select_issue(stories, prefs, set(), NOW)
        self.assertEqual(
            {item["id"] for item in issue}, {sid(1), sid(2), sid(4)})

    def test_mutes_override_keywords_and_context_topics(self):
        stories = [
            story(1, "world", NOW - 60, source="bbc",
                  title="World ocean treaty signed"),
            story(2, "technology", NOW - 120, source="ars",
                  title="New compiler release"),
            story(3, "society", NOW - 180, source="global-voices",
                  title="Public transit expansion"),
            story(4, "science", NOW - 240, source="quanta",
                  title="Telescope finds icy moon"),
        ]
        prefs = dict(DEFAULTS, topics=["science"],
                     muted=["world", "technology", "society"],
                     keywords=["ocean", "Telescope"], explore=3)
        issue = select_issue(stories, prefs, set(), NOW)
        self.assertEqual([item["id"] for item in issue], [sid(4)])
        self.assertEqual(issue[0]["reason"], "keyword")
        self.assertEqual(issue[0]["keyword"], "Telescope")
        self.assertFalse({"world", "technology", "society"}.intersection(
            topic for item in issue for topic in item["topics"]))

    def test_muted_context_topics_are_ignored_for_projects_and_recurring(self):
        stories = [
            story(10, "science", NOW - 60, source="quanta"),
            story(11, "society", NOW - 120, source="global-voices"),
            story(12, "climate", NOW - 180, source="guardian-environment"),
            story(13, "world", NOW - 240, source="bbc"),
            story(14, "technology", NOW - 300, source="ars"),
        ]
        prefs = dict(DEFAULTS, topics=["science"],
                     muted=["technology", "society"], explore=1)
        context = {
            "recent": {"technology": "Atlas", "science": "Lab"},
            "recurring": ["society", "climate"],
        }
        issue = select_issue(stories, prefs, set(), NOW, context=context)
        by_id = {item["id"]: item for item in issue}
        self.assertEqual(set(by_id), {sid(10), sid(12), sid(13)})
        self.assertEqual(by_id[sid(10)]["reason"], "follow")
        self.assertEqual(by_id[sid(10)]["project"], "Lab")
        self.assertEqual(by_id[sid(12)]["reason"], "recurring")
        self.assertEqual(by_id[sid(13)]["reason"], "explore")
        self.assertEqual(by_id[sid(13)]["discovery"], "outside")
        self.assertFalse({"technology", "society"}.intersection(
            topic for item in issue for topic in item["topics"]))

    def test_previously_read_and_hidden_filter_candidates(self):
        stories = [
            story(n, "science", NOW - n * 60, source="quanta")
            for n in range(1, 5)
        ]
        prefs = dict(DEFAULTS, topics=["science"], muted=[], explore=0)
        normal = select_issue(stories, prefs, set(), NOW)
        self.assertEqual(
            [item["id"] for item in normal], [sid(1), sid(2), sid(3), sid(4)])
        after_read = select_issue(
            stories, prefs, set(), NOW, previously_read={sid(1), sid(2)})
        self.assertEqual(
            [item["id"] for item in after_read], [sid(3), sid(4)])
        hidden = select_issue(
            stories, prefs, {sid(3)}, NOW, previously_read={sid(1), sid(2)})
        self.assertEqual([item["id"] for item in hidden], [sid(4)])
        hidden = select_issue(stories, prefs, {sid(1)}, NOW)
        self.assertEqual(
            [item["id"] for item in hidden], [sid(2), sid(3), sid(4)])

    def test_project_and_recurring_context_reasons_respect_exploration(self):
        stories = [
            story(1, "science", NOW - 60, source="quanta"),
            story(2, "technology", NOW - 120, source="ars"),
            story(3, "society", NOW - 180, source="global-voices"),
        ]
        prefs = dict(DEFAULTS, topics=["science"], muted=[], explore=0)
        context = {"recent": {"technology": "Atlas"}, "recurring": ["society"]}
        issue = select_issue(stories, prefs, set(), NOW, context=context)
        by_id = {item["id"]: item for item in issue}
        self.assertEqual(
            {item_id: item["reason"] for item_id, item in by_id.items()},
            {sid(1): "follow", sid(2): "project", sid(3): "recurring"},
        )
        self.assertEqual(by_id[sid(2)]["project"], "Atlas")
        self.assertNotIn("project", by_id[sid(3)])

        issue = select_issue(
            stories, prefs, set(), NOW,
            context={"recent": {}, "recurring": ["society"]})
        self.assertEqual({item["id"] for item in issue}, {sid(1), sid(3)})
        broad = dict(prefs, explore=1)
        issue = select_issue(
            stories, broad, set(), NOW,
            context={"recent": {}, "recurring": ["society"]})
        by_id = {item["id"]: item for item in issue}
        self.assertEqual(by_id[sid(1)]["reason"], "follow")
        self.assertEqual(by_id[sid(3)]["reason"], "recurring")
        self.assertEqual(by_id[sid(2)]["reason"], "explore")
        self.assertEqual(by_id[sid(2)]["discovery"], "adjacent")
        self.assertEqual(by_id[sid(2)]["via"], "science")

    def test_profile_switch_transition_and_read_carryover(self):
        stories = [
            story(1, "culture", NOW - 60, source="smithsonian",
                  title="Museum opens bronze age gallery"),
            story(2, "culture", NOW - 120, source="guardian-culture",
                  title="Film festival adds midnight screenings"),
            story(3, "society", NOW - 180, source="guardian-society",
                  title="Transit agency adds night buses"),
            story(4, "society", NOW - 240, source="global-voices",
                  title="Housing plan clears council vote"),
            story(5, "science", NOW - 300, source="quanta",
                  title="Telescope spots distant water plume"),
            story(6, "science", NOW - 360, source="ieee",
                  title="Lab grows synthetic cartilage"),
            story(7, "climate", NOW - 420, source="guardian-environment",
                  title="Solar farms expand across dry plains"),
            story(8, "climate", NOW - 480, source="guardian-environment",
                  title="Coral nursery survives heat spike"),
            story(9, "technology", NOW - 540, source="ars",
                  title="Open compiler reaches stable milestone"),
            story(10, "technology", NOW - 600, source="ieee",
                  title="Chip maker unveils low power design"),
            story(11, "economy", NOW - 660, source="bbc-business",
                  title="Central bank holds rates steady"),
            story(12, "economy", NOW - 720, source="dw",
                  title="Factory orders climb for third month"),
        ]
        culture = dict(DEFAULTS, topics=["culture", "society"],
                       muted=["technology"], keywords=["museum"], explore=1)
        science = dict(DEFAULTS, topics=["science", "climate"],
                       muted=["economy"], keywords=["telescope"], explore=1)
        culture_issue = select_issue(stories, culture, set(), NOW)
        self.assertEqual(culture_issue[0]["id"], sid(1))
        self.assertEqual(culture_issue[0]["reason"], "keyword")
        self.assertEqual(culture_issue[0]["keyword"], "museum")
        self.assertEqual(len(culture_issue), 5)
        self.assertEqual(
            sorted(item["reason"] for item in culture_issue),
            ["explore", "follow", "follow", "follow", "keyword"],
        )
        self.assertNotIn("technology", {
            topic for item in culture_issue for topic in item["topics"]
        })
        culture_explore, = [
            item for item in culture_issue if item["reason"] == "explore"]
        self.assertEqual(culture_explore["discovery"], "adjacent")
        self.assertEqual(culture_explore["via"], "society")

        science_issue = select_issue(stories, science, set(), NOW)
        self.assertEqual(science_issue[0]["id"], sid(5))
        self.assertEqual(science_issue[0]["reason"], "keyword")
        self.assertEqual(science_issue[0]["keyword"], "telescope")
        self.assertEqual(len(science_issue), 5)
        self.assertEqual(
            sorted(item["reason"] for item in science_issue),
            ["explore", "follow", "follow", "follow", "keyword"],
        )
        self.assertNotIn("economy", {
            topic for item in science_issue for topic in item["topics"]
        })
        science_explore, = [
            item for item in science_issue if item["reason"] == "explore"]
        self.assertEqual(science_explore["discovery"], "adjacent")
        self.assertIn(science_explore["via"], {"science", "climate"})

        read = {item["id"] for item in culture_issue[:3]}
        next_day = select_issue(stories, science, set(), NOW + DAY,
                                previously_read=read)
        next_ids = {item["id"] for item in next_day}
        self.assertEqual(next_ids & read, set())
        self.assertEqual(next_day[0]["id"], sid(5))
        self.assertEqual(next_day[0]["keyword"], "telescope")
        self.assertNotIn("economy", {
            topic for item in next_day for topic in item["topics"]
        })
        self.assertNotEqual(culture_issue[0]["id"], science_issue[0]["id"])

    def test_publisher_penalty_spreads_selection_across_publishers(self):
        stories = [
            story(n, "science", NOW - n * 60,
                  source="bbc" if n <= 4 else "dw")
            for n in range(1, 8)
        ]
        prefs = dict(DEFAULTS, topics=["science"], muted=[], explore=0)
        issue = select_issue(stories, prefs, set(), NOW)
        ids = {item["id"] for item in issue}
        self.assertEqual(len(issue), 6)
        self.assertEqual(ids, {sid(1), sid(2), sid(3), sid(5), sid(6), sid(7)})
        self.assertNotIn(sid(4), ids)
        self.assertEqual(
            [sum(item["source"] == name for item in issue) for name in ("bbc", "dw")],
            [3, 3],
        )

    def test_topic_penalty_balances_followed_topics(self):
        stories = [
            story(n, "science", NOW - n * 60, source="bbc")
            for n in range(1, 6)
        ] + [
            story(n, "culture", NOW - n * 60, source="bbc")
            for n in range(6, 9)
        ]
        prefs = dict(DEFAULTS, topics=["science", "culture"], muted=[], explore=0)
        issue = select_issue(stories, prefs, set(), NOW)
        self.assertEqual(len(issue), 6)
        self.assertEqual(
            {item["id"] for item in issue},
            {sid(1), sid(2), sid(3), sid(6), sid(7), sid(8)},
        )
        self.assertEqual(
            {
                topic: sum(item["topic"] == topic for item in issue)
                for topic in ("science", "culture")
            },
            {"science": 3, "culture": 3},
        )

    def test_publisher_brands_and_group_story_coverage(self):
        self.assertEqual(publisher({"source": "bbc"}), "BBC News")
        self.assertEqual(publisher({"source": "bbc-business"}), "BBC News")
        self.assertEqual(publisher({"source": "guardian-culture"}), "The Guardian")
        self.assertEqual(publisher({"source": "guardian-society"}), "The Guardian")
        self.assertNotEqual(publisher({"source": "bbc"}), publisher({"source": "dw"}))

        base = "Coastal telescope captures rare comet passage"
        stories = [
            story(1, "science", NOW - 60, source="quanta", title=base),
            story(2, "science", NOW - 120, source="smithsonian",
                  title=base + " over northern islands"),
            story(3, "science", NOW - 180, source="bbc",
                  title=base + " tonight"),
            story(4, "science", NOW - 240, source="dw",
                  title=base + " recap"),
        ]
        grouped = group_stories(stories)
        self.assertEqual(len(grouped), 1)
        self.assertEqual(grouped[0]["id"], sid(1))
        self.assertEqual(
            [entry["source"] for entry in grouped[0]["coverage"]],
            ["smithsonian", "bbc"],
        )
        self.assertEqual(
            [set(entry) for entry in grouped[0]["coverage"]],
            [{"url", "source", "title"}, {"url", "source", "title"}],
        )
        self.assertEqual(
            grouped[0]["coverage"][0]["title"],
            base + " over northern islands",
        )
        selected = select_issue(
            stories, dict(DEFAULTS, topics=["science"], muted=[], explore=0),
            set(), NOW)
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["id"], sid(1))
        self.assertEqual(
            [entry["source"] for entry in selected[0]["coverage"]],
            ["smithsonian", "bbc"],
        )

        same = group_stories([
            story(10, "science", NOW - 60, source="bbc", title=base),
            story(11, "science", NOW - 120, source="bbc-business",
                  title=base + " update"),
        ])
        self.assertEqual(len(same), 1)
        self.assertEqual(same[0]["id"], sid(10))
        self.assertEqual(same[0]["coverage"], [])

        title = "Deep sea robot maps hidden hydrothermal vents"
        timed = group_stories([
            story(20, "science", NOW, source="quanta", title=title),
            story(21, "science", NOW - 2 * DAY, source="smithsonian",
                  title=title),
            story(22, "science", NOW - 2 * DAY - 1, source="dw", title=title),
        ])
        self.assertEqual([item["id"] for item in timed], [sid(20), sid(22)])
        self.assertEqual(
            [entry["source"] for entry in timed[0]["coverage"]],
            ["smithsonian"],
        )
        self.assertEqual(timed[1]["coverage"], [])

        normalized = group_stories([
            story(30, "science", NOW, source="bbc",
                  title="Telescope Discovers Water Plume On Distant Moon!"),
            story(31, "science", NOW - 60, source="dw",
                  title="telescope discovers water plume on distant moon"),
        ])
        self.assertEqual(len(normalized), 1)
        self.assertEqual(
            [entry["source"] for entry in normalized[0]["coverage"]], ["dw"])

    def test_meaningful_distinct_titles_are_kept_separate(self):
        stories = [
            story(n, "science", NOW - n * 60, source="quanta")
            for n in range(1, 7)
        ]
        grouped = group_stories(stories)
        self.assertEqual(len(grouped), 6)
        self.assertTrue(all(item["coverage"] == [] for item in grouped))
        titles = [item["title"] for item in grouped]
        self.assertEqual(len(set(titles)), 6)
        self.assertTrue(all(len(title) >= 20 for title in titles))
        prefs = dict(DEFAULTS, topics=["science"], muted=[], explore=0)
        issue = select_issue(stories, prefs, set(), NOW)
        self.assertEqual(len(issue), 6)
        self.assertEqual({item["title"] for item in issue}, set(titles))
        self.assertTrue(all(item["coverage"] == [] for item in issue))

        short = group_stories([
            story(20, "world", NOW - 60, source="bbc", title="Election"),
            story(21, "world", NOW - 120, source="dw", title="Election results"),
        ])
        self.assertEqual([item["id"] for item in short], [sid(20), sid(21)])


class ActivityProfileTests(unittest.TestCase):
    def test_project_status_transitions_feed_selector_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            connection = activity.new_connection("codex", tmp, "Atlas")
            ident = connection["project"]
            recent = activity.observe(
                [("Please improve public transit scheduling and technology stack.",
                  NOW - DAY)], NOW)
            waiting = activity.profile([connection], {}, {}, NOW)
            self.assertEqual(waiting["projects"][0]["status"], "waiting")
            self.assertEqual(waiting["recent"], {})
            inactive = activity.profile(
                [connection],
                {connection["id"]: activity.observe(
                    [("Fresh science report", NOW - 8 * DAY)], NOW)},
                {}, NOW)
            self.assertEqual(inactive["projects"][0]["status"], "inactive")
            self.assertEqual(inactive["recent"], {})

            work = activity.profile(
                [connection], {connection["id"]: recent}, {}, NOW)
            project = work["projects"][0]
            self.assertEqual(project["status"], "recent")
            self.assertEqual(project["topics"], ["society", "technology"])
            self.assertEqual(
                work["recent"], {"society": "Atlas", "technology": "Atlas"})
            self.assertEqual(project["completionAt"], 0)
            self.assertFalse(project["newActivity"])

            summary = activity.merge(
                recent,
                activity.observe(
                    [("This project is complete.", NOW - 2 * DAY)], NOW),
                NOW,
            )
            review = activity.profile(
                [connection], {connection["id"]: summary}, {}, NOW)
            project = review["projects"][0]
            self.assertEqual(project["status"], "review")
            self.assertEqual(project["completionAt"], NOW - 2 * DAY)
            self.assertEqual(review["recent"], {})

            completed_at = NOW - 6 * 3600
            decisions = {ident: {"status": "completed", "at": completed_at}}
            done = activity.profile(
                [connection], {connection["id"]: summary}, decisions, NOW)
            project = done["projects"][0]
            self.assertEqual(project["status"], "completed")
            self.assertEqual(project["completionAt"], completed_at)
            self.assertFalse(project["newActivity"])
            self.assertEqual(done["recent"], {})

            resumed = activity.merge(
                summary,
                activity.observe(
                    [("We resumed work on public transit and technology.",
                      NOW - 600)], NOW),
                NOW,
            )
            again = activity.profile(
                [connection], {connection["id"]: resumed}, decisions, NOW)
            project = again["projects"][0]
            self.assertEqual(project["status"], "completed")
            self.assertTrue(project["newActivity"])
            self.assertEqual(project["completionAt"], completed_at)
            self.assertEqual(again["recent"], {})

            reopened = activity.profile(
                [connection], {connection["id"]: resumed},
                {ident: {"status": "open", "at": NOW}}, NOW)
            project = reopened["projects"][0]
            self.assertEqual(project["status"], "recent")
            self.assertFalse(project["newActivity"])
            self.assertEqual(project["completionAt"], 0)
            self.assertEqual(
                reopened["recent"], {"society": "Atlas", "technology": "Atlas"})

            science = story(1, "science", NOW - 60, source="quanta")
            technology = story(2, "technology", NOW - 120, source="ars")
            prefs = dict(DEFAULTS, topics=["science"], muted=[], explore=0)
            issue = select_issue([science, technology], prefs, set(), NOW,
                                 context=work)
            by_id = {item["id"]: item for item in issue}
            self.assertEqual(set(by_id), {sid(1), sid(2)})
            self.assertEqual(by_id[sid(1)]["reason"], "follow")
            self.assertEqual(by_id[sid(2)]["reason"], "project")
            self.assertEqual(by_id[sid(2)]["project"], "Atlas")
            after = select_issue([science, technology], prefs, set(), NOW,
                                 context=done)
            self.assertEqual([item["id"] for item in after], [sid(1)])
            broad = dict(prefs, explore=1)
            after = select_issue([science, technology], broad, set(), NOW,
                                 context=done)
            by_id = {item["id"]: item for item in after}
            self.assertEqual(set(by_id), {sid(1), sid(2)})
            self.assertEqual(by_id[sid(2)]["reason"], "explore")
            self.assertEqual(by_id[sid(2)]["discovery"], "adjacent")
            self.assertEqual(by_id[sid(2)]["via"], "science")
            self.assertNotIn("project", by_id[sid(2)])

    def test_recurring_topics_need_three_days_across_seven_and_recent_activity(self):
        with tempfile.TemporaryDirectory() as tmp:
            def summarize(times):
                connection = activity.new_connection("opencode", tmp, "Fieldwork")
                summary = {"days": {}, "completion": 0}
                for at in times:
                    observed = activity.observe(
                        [("Fresh science report", at)], NOW)
                    summary = activity.merge(summary, observed, NOW)
                return activity.profile(
                    [connection], {connection["id"]: summary}, {}, NOW)

            active = summarize([NOW - 10 * DAY, NOW - 5 * DAY, NOW - DAY])
            self.assertEqual(active["recurring"], ["science"])
            self.assertEqual(active["recent"], {"science": "Fieldwork"})
            too_close = summarize([NOW - 5 * DAY, NOW - 3 * DAY, NOW - DAY])
            self.assertEqual(too_close["recurring"], [])
            self.assertEqual(too_close["recent"], {"science": "Fieldwork"})
            two_days = summarize([NOW - 10 * DAY, NOW - DAY])
            self.assertEqual(two_days["recurring"], [])
            stale = summarize([NOW - 30 * DAY, NOW - 27 * DAY, NOW - 23 * DAY])
            self.assertEqual(stale["recurring"], [])


class PreferenceValidationTests(unittest.TestCase):
    def test_exploration_levels_and_mute_normalization(self):
        payload = dict(
            DEFAULTS,
            topics=["world", "science"],
            muted=["world"],
            sources=["bbc", "bbc"],
            explore=3,
            keywords=["  New York ", "new york", "Climate "],
        )
        result = preferences(payload)
        self.assertEqual(result["topics"], ["science"])
        self.assertEqual(result["muted"], ["world"])
        self.assertEqual(result["sources"], ["bbc"])
        self.assertEqual(result["explore"], 3)
        self.assertEqual(result["keywords"], ["New York", "Climate"])
        for bad in (-1, 4, True, "1", 1.0):
            with self.subTest(explore=bad), self.assertRaises(Invalid):
                preferences(dict(DEFAULTS, explore=bad))
        with self.assertRaises(Invalid):
            preferences(dict(DEFAULTS, topics=["unknown"]))
        with self.assertRaises(Invalid):
            preferences(dict(DEFAULTS, muted=["unknown"]))


if __name__ == "__main__":
    unittest.main()
